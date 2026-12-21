"""Replacement prints use scheduled piece counts, current plate sizes and the order lock."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select, text

from core.base import JobStatus
from core.db import get_db
from core.models import AuditLog
from core.registry import registry
from modules.jobs.routes import jobs_lifecycle
from modules.orders.owed import JOB_PIECE_STATUS
from modules.orders.production import Execution, OrderFulfillmentService
from modules.orders.routes import orders_owed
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
    client.app.include_router(orders_owed.router)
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


def shown_plan(view):
    return {"expected": [
        {"order_item_id": line["order_item_id"], "model_id": component["model_id"], "owed": component["owed"]}
        for line in view["items"] for component in line["components"] if component["owed"] > 0
    ]}


def queue_shown(client, order_id):
    response = client.post(f"/orders/{order_id}/queue-owed", json=shown_plan(owed(client, order_id)))
    assert response.status_code == 200, response.text
    return response.json()


def refused(client, order_id):
    view = owed(client, order_id)
    assert not view["can_queue"] and view["reason"]
    response = client.post(f"/orders/{order_id}/queue-owed", json=shown_plan(view))
    assert response.status_code == 409 and response.json()["detail"] == view["reason"]
    return view["reason"]


def schedule(order, db):
    client, _, order_id = order
    result = post(client, f"/orders/{order_id}/schedule")
    assert [job["quantity_on_bed"] for job in result["details"]] == [4, 4, 2]
    return [job["id"] for job in snapshot(db, order_id)["jobs"]]


def test_orders_router_registers_the_dedicated_owed_routes_once():
    from modules.orders.routes import router

    expected = {
        "/orders/{order_id}/owed": {"GET"},
        "/orders/{order_id}/queue-owed": {"POST"},
    }
    routes = [route for route in router.routes if route.path in expected]
    assert len(routes) == len(expected)
    assert {route.path: route.methods for route in routes} == expected
    assert all(route.endpoint.__module__ == "modules.orders.routes.orders_owed" for route in routes)


def test_failed_plate_and_replacement_fulfill_exactly_once(order, review_db):
    client, _, order_id = order
    a, b, c = schedule(order, review_db)
    original = snapshot(review_db, order_id)
    assert client.post(f"/orders/{order_id}/schedule").json()["detail"] == (
        "This order has already been scheduled. Use Queue what is still owed to replace failed or cancelled prints.")
    post(client, f"/jobs/{a}/complete")
    post(client, f"/jobs/{b}/fail")
    post(client, f"/jobs/{c}/complete")
    assert snapshot(review_db, order_id)["status"] == "partial"
    retry = client.post(f"/orders/{order_id}/schedule")
    assert retry.status_code == 409 and "Queue what is still owed" in retry.json()["detail"]
    line, = owed(client, order_id)["items"]
    component, = line["components"]
    assert [component[k] for k in ("needed", "completed", "in_hand", "lost", "owed", "jobs_needed")] == [10, 6, 0, 4, 4, 1]
    # Later product edits must not change the order's scheduled requirements.
    review_db.execute(text("UPDATE product_components SET quantity_needed=7 WHERE product_id=101"))
    review_db.commit()
    result = queue_shown(client, order_id)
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
    result = queue_shown(client, order_id)
    assert [j["quantity_on_bed"] for j in result["details"]] == [3, 1]
    first_replacement = result["details"][0]["job_id"]
    post(client, f"/jobs/{first_replacement}/fail")
    component, = owed(client, order_id)["items"][0]["components"]
    assert (component["lost"], component["in_hand"], component["owed"]) == (7, 7, 3)
    assert [j["quantity_on_bed"] for j in queue_shown(client, order_id)["details"]] == [3]
    assert refused(client, order_id) == "Nothing owed"


def test_only_short_component_is_replaced(order, review_db):
    client, _, order_id = order
    assert client.post("/products/101/components", json={"model_id": 103, "quantity_needed": 2}).status_code == 200
    post(client, f"/orders/{order_id}/schedule")
    review_db.execute(text("UPDATE jobs SET status='cancelled' WHERE model_id=101"))
    review_db.commit()
    a, b = owed(client, order_id)["items"][0]["components"]
    assert (a["needed"], a["owed"], b["needed"], b["in_hand"], b["owed"]) == (10, 10, 20, 20, 0)
    assert {j["model"] for j in queue_shown(client, order_id)["details"]} == {"Own model"}


def test_every_job_state_is_classified():
    assert all(type(key) is str for key in JOB_PIECE_STATUS)
    assert set(JOB_PIECE_STATUS) == {state.value for state in JobStatus}
    assert {state for state, category in JOB_PIECE_STATUS.items() if category == "lost"} == {"rejected", "cancelled", "failed"}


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
    response = client.post(f"/orders/{order_id}/schedule")
    assert response.status_code == 409
    assert response.json()["detail"] == f"This order is {state}."


@pytest.mark.parametrize("state", ["shipped", "cancelled", "fulfilled"])
def test_closed_order_status_precedes_stale_plan(order, review_db, state):
    client, _, order_id = order
    first, *_ = schedule(order, review_db)
    post(client, f"/jobs/{first}/fail")
    body = shown_plan(owed(client, order_id))
    queue_shown(client, order_id)
    review_db.execute(text("UPDATE orders SET status=:state WHERE id=:id"), {"state": state, "id": order_id})
    review_db.commit()

    response = client.post(f"/orders/{order_id}/queue-owed", json=body)
    assert response.status_code == 409
    assert response.json()["detail"] == f"This order is {state}."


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
    body = shown_plan(owed(client, order_id))
    actor["role"] = "viewer"
    view = owed(client, order_id)
    assert view["items"][0]["components"][0]["lost"] == 10
    assert not view["can_queue"] and "permission" in view["reason"]
    assert client.post(f"/orders/{order_id}/queue-owed", json=body).status_code == 403
    actor.update(role="operator", _auth_kind="user_api_token", _token_scopes=["read"])
    assert not owed(client, order_id)["can_queue"]
    assert client.post(f"/orders/{order_id}/queue-owed", json=body).status_code == 403
    actor.update(_auth_kind="session_jwt", _token_scopes=[], group_id=2)
    assert client.get(f"/orders/{order_id}/owed").status_code == 404
    assert client.post(f"/orders/{order_id}/queue-owed", json=body).status_code == 404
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
    assert queue_shown(client, order_id)["jobs_created"] == 3


@pytest.mark.parametrize("review_db", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_concurrent_posts_queue_one_set(order, review_db, monkeypatch):
    client, _, order_id = order
    first, *_ = schedule(order, review_db)
    post(client, f"/jobs/{first}/fail")
    body = shown_plan(owed(client, order_id))
    barrier = Barrier(2)
    original = OrderFulfillmentService.lock_orders

    def together(self, executor, ids):
        barrier.wait(timeout=10)
        return original(self, executor, ids)

    monkeypatch.setattr(OrderFulfillmentService, "lock_orders", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(f"/orders/{order_id}/queue-owed", json=body), range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert [job["quantity_on_bed"] for job in snapshot(review_db, order_id)["jobs"]] == [4, 4, 2, 4]


def test_changed_plan_requires_new_confirmation(order, review_db):
    client, _, order_id = order
    first, second, _ = schedule(order, review_db)
    post(client, f"/jobs/{first}/fail")
    body = shown_plan(owed(client, order_id))
    post(client, f"/jobs/{second}/fail")
    before = snapshot(review_db, order_id)
    response = client.post(f"/orders/{order_id}/queue-owed", json=body)
    assert response.status_code == 409
    assert response.json()["detail"] == "What is still owed has changed. Check the new numbers and try again."
    assert snapshot(review_db, order_id) == before
    assert [job["quantity_on_bed"] for job in queue_shown(client, order_id)["details"]] == [4, 4]
    response = client.post(f"/orders/{order_id}/queue-owed", json=body)
    assert response.status_code == 409
    assert response.json()["detail"] == "What is still owed has changed. Check the new numbers and try again."


def test_newly_owed_component_requires_confirmation_even_if_first_is_unchanged(order, review_db):
    client, _, order_id = order
    assert client.post("/products/101/components", json={"model_id": 103, "quantity_needed": 1}).status_code == 200
    post(client, f"/orders/{order_id}/schedule")
    review_db.execute(text("UPDATE jobs SET status='failed' WHERE model_id=101"))
    review_db.commit()
    body = shown_plan(owed(client, order_id))
    review_db.execute(text("UPDATE jobs SET status='failed' WHERE model_id=103"))
    review_db.commit()
    before = snapshot(review_db, order_id)
    path = f"/orders/{order_id}/queue-owed"
    response = client.post(path, json=body)
    assert response.status_code == 409
    assert response.json()["detail"] == "What is still owed has changed. Check the new numbers and try again."
    assert snapshot(review_db, order_id) == before
    fresh = shown_plan(owed(client, order_id))
    fresh["expected"].reverse()
    response = client.post(path, json=fresh)
    assert response.status_code == 200
    assert response.json()["jobs_created"] == 13


def test_invalid_queue_plan_has_readable_refusal(order, review_db):
    client, _, order_id = order
    first, *_ = schedule(order, review_db)
    post(client, f"/jobs/{first}/fail")
    entry, = shown_plan(owed(client, order_id))["expected"]
    before = snapshot(review_db, order_id)
    path = f"/orders/{order_id}/queue-owed"
    for request in ({}, {"content": "{", "headers": {"Content-Type": "application/json"}},
                    {"json": {}}, {"json": {"expected": {}}}, {"json": {"expected": [entry, entry]}},
                    {"json": {"expected": [dict(entry, owed=True)]}}):
        response = client.post(path, **request)
        assert response.status_code == 422
        assert isinstance(response.json()["detail"], str) and response.json()["detail"].endswith(".")
    assert snapshot(review_db, order_id) == before


def test_closed_order_with_hidden_product_gives_both_reasons(order, review_db):
    client, _, order_id = order
    schedule(order, review_db)
    review_db.execute(text("UPDATE orders SET status='shipped' WHERE id=:id"), {"id": order_id})
    review_db.execute(text("UPDATE products SET org_id=2 WHERE id=101"))
    review_db.commit()
    view = owed(client, order_id)
    assert view["reason"] == "This order is shipped."
    line, = view["items"]
    assert line["reason"] == "An ordered product is missing or you cannot view it."
    assert line["components"] == []


def test_second_component_bind_failure_rolls_back_request(order, review_db, monkeypatch):
    client, _, order_id = order
    assert client.post("/products/101/components", json={"model_id": 103, "quantity_needed": 1}).status_code == 200
    post(client, f"/orders/{order_id}/schedule")
    review_db.execute(text("UPDATE jobs SET status='failed'"))
    review_db.commit()
    body = shown_plan(owed(client, order_id))
    before = review_db.execute(text("SELECT id FROM jobs ORDER BY id")).scalars().all()
    original = OrderFulfillmentService.bind_job
    bound = []

    def fail_second_component(self, db, job):
        if job.model_id == 103:
            assert bound
            raise RuntimeError("second component failed")
        original(self, db, job)
        bound.append(job.id)

    # Observe the request transaction before Session.close() can roll it back.
    monkeypatch.setitem(client.app.dependency_overrides, get_db, lambda: review_db)
    monkeypatch.setattr(OrderFulfillmentService, "bind_job", fail_second_component)
    with pytest.raises(RuntimeError, match="second component failed"):
        client.post(f"/orders/{order_id}/queue-owed", json=body)
    assert review_db.execute(text("SELECT id FROM jobs ORDER BY id")).scalars().all() == before


@pytest.mark.parametrize("status_type", [str, JobStatus])
def test_reconciliation_counts_completed_status_from_adapter(order, review_db, monkeypatch, status_type):
    client, _, order_id = order
    first, *_ = schedule(order, review_db)
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=:id"), {"id": first})
    rows = Execution.rows

    def typed_status(self, statement, params=None):
        result = rows(self, statement, params)
        for row in result:
            if row.get("matching_status") is not None:
                row["matching_status"] = status_type(row["matching_status"])
        return result

    monkeypatch.setattr(Execution, "rows", typed_status)
    OrderFulfillmentService().reconcile_orders(review_db, [order_id])
    quantity = review_db.execute(text("SELECT fulfilled_quantity FROM order_items WHERE order_id=:id"), {"id": order_id})
    assert quantity.scalar_one() == 4
