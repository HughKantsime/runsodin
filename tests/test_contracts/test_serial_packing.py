"""Packing capacity, order visibility, shipping locks and both order-tag formats."""
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
import json
from io import BytesIO
from pathlib import Path
from threading import Barrier

import pytest
from fastapi import HTTPException
from PIL import Image
from pypdf import PdfReader
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.config import settings
from core.schema import bootstrap_database
from modules.jobs.serial_packing import pack_piece
from modules.orders.routes import router
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_serial_labels import labels
from tests.test_contracts.test_serial_sequences import farm
from tests.test_contracts.test_traceability import world


@pytest.fixture
def packing(labels):
    client, engine, user, _ = labels
    client.app.include_router(router, prefix="/api")
    with engine.begin() as db:
        db.exec_driver_sql("INSERT INTO product_components(product_id,model_id,quantity_needed) VALUES(11,14,1)")
        db.execute(text("UPDATE orders SET order_number='Original' WHERE id=12"))
        db.execute(text("INSERT INTO orders(id,org_id,order_number) VALUES(22,1,'Second'),(32,2,'Other farm')"))
        db.execute(text("INSERT INTO order_items(id,order_id,product_id,quantity,fulfilled_quantity) VALUES(23,22,11,1,0),(24,22,11,2,0)"))
    return labels


def pack(client, serial="W-01", order=12):
    return client.post(f"/api/serials/{serial}/pack", json={"order_id": order})


def test_packing_routes_registered_before_matching_order_routes():
    from starlette.routing import Match

    for path in ("/orders/packing-reference", "/orders/12/tag"):
        scope = {"type": "http", "path": path, "method": "GET"}
        first = next(route for route in router.routes if route.matches(scope)[0] == Match.FULL)
        assert first.endpoint.__module__ == "modules.orders.routes.packing"


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_migration_up(native_engine):
    old = import_module("core.schema.migrations.081_serial_sequences")
    new = import_module("core.schema.migrations.084_serial_packing")
    with native_engine.begin() as db:
        for table in ("groups", "jobs", "orders", "order_items", "users"):
            db.exec_driver_sql(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY)")
        old.apply(db)
        db.exec_driver_sql("INSERT INTO jobs(id) VALUES(1)")
        db.exec_driver_sql("""INSERT INTO serial_sequences(id,name,scope_kind,prefix,date_part,pad,next_value,reset,period_key,active)
            VALUES(1,'Pieces','all','','',2,2,'never','',TRUE)""")
        db.exec_driver_sql("INSERT INTO piece_serials(serial,sequence_id,job_id,attempt,piece_index) VALUES('01',1,1,0,1)")
        new.apply(db)
        new.apply(db)
        assert db.exec_driver_sql("SELECT serial,packed_order_id,packed_order_item_id,packed_at,packed_by FROM piece_serials").one() == (
            "01", None, None, None, None)


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_restored_packing_schema_and_cleanup_guards(native_engine):
    from modules.system.backup_service import BackupValidationError, validate_database
    bootstrap_database(native_engine)
    with native_engine.begin() as db:
        db.exec_driver_sql("DELETE FROM odin_schema_migrations WHERE migration_id IN "
                           "('python:081-serial-sequences','python:084-serial-packing')")
    assert bootstrap_database(native_engine)["applied"] == ["python:081-serial-sequences","python:084-serial-packing"]
    path = Path(native_engine.url.database)
    assert validate_database(path)["table_count"] > 0
    with native_engine.begin() as db:
        db.exec_driver_sql("DROP TRIGGER clear_packing_on_delete_orders")
    with pytest.raises(BackupValidationError, match="missing required canonical"):
        validate_database(path)


@pytest.mark.parametrize("base,fmt", [("", "png"), ("https://example.invalid/farm/", "pdf")])
def test_order_tag(packing, monkeypatch, base, fmt):
    client, _, user, license = packing
    from modules.inventory import label_render
    original = label_render.draw_label
    rendered = []
    def paint(layout, values, payload):
        rendered.append((values, payload("code")))
        return original(layout, values, payload)
    monkeypatch.setattr(label_render, "draw_label", paint)
    monkeypatch.setattr(settings, "odin_public_url", base)
    user.update(role="viewer", group_id=1)
    response = client.get("/api/orders/12/tag?format=" + fmt)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert rendered == [({"order.number": "Original"}, base + "orders?order=12" if base else "ODIN-ORDER-12")]
    if fmt == "pdf":
        assert len(PdfReader(BytesIO(response.content)).pages) == 1
    else:
        assert Image.open(BytesIO(response.content)).format == "PNG"
    assert client.get("/api/orders/32/tag").status_code == 404
    license.has_feature.return_value = False
    assert client.get("/api/orders/12/tag").status_code == 403


def test_resolve_order_number_without_customer_fields(packing):
    client, engine, user, license = packing
    user.update(group_id=1)
    path = "/api/orders/packing-reference"
    for params in ({"order_number": "Original"}, {"order_id": 12}):
        assert client.get(path, params=params).json() == {"id": 12, "order_number": "Original"}
    assert client.get(path, params={"order_number": "Other farm"}).status_code == 404
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE orders SET order_number='Original' WHERE id IN (22,32)")
    assert client.get(path, params={"order_number": "Original"}).status_code == 409
    license.has_feature.return_value = False
    assert client.get(path, params={"order_id": 12}).status_code == 403


def test_serial_lookup_omits_customer_fields(packing):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("""UPDATE orders SET customer_name='Packing Test Customer',
            customer_email='packing-test@example.invalid' WHERE id=12""")
    assert pack(client).status_code == 200
    response = client.get("/api/serials/W-01?details=true")
    assert response.status_code == 200
    assert response.json()["packed"] == {"order_id": 12, "order_number": "Original"}
    for private in ("customer_name", "customer_email", "Packing Test Customer", "packing-test@example.invalid"):
        assert private not in response.text


def test_printed_piece_and_undo(packing):
    client, engine, user, _ = packing
    user.update(role="operator", group_id=1)
    assert pack(client, order=22).json()["detail"] == "This piece was printed for order Original."
    response = pack(client)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["serial"] == "W-01" and data["packed_count"] == data["pieces_needed"] == data["quantity"] == 1
    assert data["packed"] == {"order_id": 12, "order_number": "Original", "order_item_id": 13, "packed_at": data["packed"]["packed_at"]}
    assert data["packed"]["packed_at"]
    assert pack(client).json()["detail"] == "This piece is already packed for order Original."
    assert pack(client, "W-02").json()["detail"] == "This order line has no room for another piece."
    assert client.get("/api/serials/W-01?details=true").json()["packed"] == {"order_id":12, "order_number":"Original"}
    item, = client.get("/api/orders/12").json()["items"]
    assert item["packed_count"] == item["pieces_needed"] == 1 and item["packed_serials"] == ["W-01"]
    user.update(role="viewer")
    item, = client.get("/api/orders/12").json()["items"]
    assert "packed_count" not in item and "packed_serials" not in item and "pieces_needed" not in item
    user.update(role="operator", _auth_kind="user_api_token", _token_scopes=["read:jobs"])
    assert client.get("/api/serials/W-01?details=true").json()["packed"] == {"packed": True}
    user.update(_token_scopes=["read", "write"])
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT packed_by FROM piece_serials WHERE serial='W-01'").scalar_one() == user["id"]
    assert client.delete("/api/serials/W-01/pack?order_id=22").status_code == 409
    assert client.delete("/api/serials/W-01/pack").status_code == 204
    assert "packed" not in client.get("/api/serials/W-01?details=true").json()
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT packed_by,packed_at,packed_order_id,packed_order_item_id FROM piece_serials WHERE serial='W-01'").one() == (None,)*4
        assert db.exec_driver_sql("SELECT action FROM audit_logs WHERE action IN ('piece.packed','piece.unpacked') ORDER BY id").scalars().all() == [
            "piece.packed","piece.unpacked"]


def test_stock_capacity_and_deletion(packing):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE piece_serials SET order_item_id=NULL,product_id=NULL")
    for serial, line in [("W-01",23), ("W-02",24)]:
        assert pack(client, serial, 22).json()["packed"]["order_item_id"] == line
    items = client.get("/api/orders/22").json()["items"]
    assert {i["id"]: i["packed_serials"] for i in items} == {23:["W-01"],24:["W-02"]}
    with engine.begin() as db:
        db.exec_driver_sql("DELETE FROM orders WHERE id=22")
        assert db.exec_driver_sql("SELECT packed_order_id,packed_order_item_id,packed_at,packed_by FROM piece_serials").all() == [(None,)*4]*2


@pytest.mark.parametrize("historical", [False, True])
def test_stock_packing_uses_ordered_quantity_times_bom(packing, historical):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE order_items SET quantity=3 WHERE id=13")
        if historical:  # A hand-confirmed line has no production components.
            db.exec_driver_sql("""INSERT INTO order_production_items(order_item_id,order_id,product_id,ordered_quantity,mode,confirmed_quantity)
                VALUES(13,12,11,3,'historical',0)""")
        db.exec_driver_sql("UPDATE product_components SET quantity_needed=2 WHERE product_id=11")
        db.exec_driver_sql("UPDATE piece_serials SET order_item_id=NULL, product_id=NULL")
        for index in range(3, 8):
            db.execute(text("""INSERT INTO piece_serials(serial,org_id,sequence_id,job_id,attempt,piece_index,model_id)
                SELECT :serial,org_id,sequence_id,job_id,attempt,:index,model_id FROM piece_serials WHERE serial='W-01'"""),
                {"serial": f"W-{index:02}", "index": index})
    for count in range(1, 7):
        response = pack(client, f"W-{count:02}")
        assert response.status_code == 200, response.text
        line = response.json()
        assert (line["packed_count"], line["pieces_needed"], line["quantity"]) == (count, 6, 3)
    refused = pack(client, "W-07")
    assert refused.status_code == 409
    assert refused.json()["detail"] == "This order has no open line for this piece."
    item, = client.get("/api/orders/12").json()["items"]
    assert (item["packed_count"], item["pieces_needed"], item["quantity"]) == (6, 6, 3)


def test_packing_limits_each_scheduled_model_on_its_line(packing):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("INSERT INTO models(id,name,org_id) VALUES(15,'Base',1),(16,'Extra',1)")
        db.exec_driver_sql("""INSERT INTO order_production_items(order_item_id,order_id,product_id,ordered_quantity,mode,confirmed_quantity)
            VALUES(13,12,11,1,'printed',0)""")
        db.exec_driver_sql("""INSERT INTO order_production_components(order_item_id,model_id,pieces_per_unit)
            VALUES(13,14,1),(13,15,1)""")
        db.exec_driver_sql("UPDATE product_components SET model_id=16 WHERE product_id=11")
    first = pack(client)
    assert first.status_code == 200
    assert first.json()["pieces_needed"] == 2
    assert pack(client, "W-02").status_code == 409  # Model 14 is full, model 15 is still needed.
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE piece_serials SET model_id=16 WHERE serial='W-02'")
    refused = pack(client, "W-02")
    assert refused.status_code == 409
    assert refused.json()["detail"] == "This order has no open line for this piece."
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE piece_serials SET model_id=15 WHERE serial='W-02'")
    second = pack(client, "W-02").json()
    assert (second["packed_count"], second["pieces_needed"], second["quantity"]) == (2, 2, 1)
    item, = client.get("/api/orders/12").json()["items"]
    assert (item["packed_count"], item["pieces_needed"], item["quantity"]) == (2, 2, 1)


def test_stock_order_line_edit_and_delete(packing):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE piece_serials SET order_item_id=NULL,product_id=NULL")
        db.exec_driver_sql("UPDATE order_items SET quantity=2 WHERE id=23")
    assert pack(client, "W-01", 22).status_code == pack(client, "W-02", 22).status_code == 200
    assert client.patch("/api/orders/22/items/23", json={"quantity": 1}).status_code == 409
    assert client.delete("/api/orders/22/items/23").status_code == 204
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT packed_order_id,packed_order_item_id,packed_at,packed_by FROM piece_serials").all() == [(None,)*4]*2


def test_refusals_and_isolation(packing):
    client, engine, user, license = packing
    assert pack(client, order=32).status_code == 404  # Even a platform admin cannot cross owners.
    assert pack(client, "missing").status_code == 404
    user.update(role="operator", group_id=2)
    assert pack(client, order=32).status_code == 404
    user.update(group_id=1)
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE piece_serials SET order_item_id=NULL,product_id=NULL,model_id=NULL")
    response = pack(client)
    assert response.status_code == 409
    assert response.json()["detail"] == "This piece has no model and cannot be packed for an order."
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE piece_serials SET model_id=14,product_id=101")
    assert pack(client).json()["detail"] == "This order has no open line for this piece."
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE piece_serials SET packed_order_id=32")
    assert pack(client).json()["detail"] == "This piece is already packed."
    for status in ("cancelled", "shipped"):
        with engine.begin() as db:
            db.execute(text("UPDATE orders SET status=:status WHERE id=12"), {"status":status})
        assert pack(client).json()["detail"] == f"This order has already been {status}."
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE piece_serials SET packed_order_id=12")
    assert client.delete("/api/serials/W-01/pack").status_code == 409
    license.has_feature.return_value = False
    assert pack(client).status_code == client.delete("/api/serials/W-01/pack").status_code == 403


@pytest.mark.parametrize("restriction", ["viewer","jobs.traceability","orders.ship","read-only"])
def test_both_rights_required(packing, restriction):
    client, engine, user, _ = packing
    user.update(group_id=1, role="viewer" if restriction == "viewer" else "operator")
    if restriction == "read-only":
        user.update(_auth_kind="user_api_token", _token_scopes=["read"])
    elif restriction != "viewer":
        rights = {key: ["operator"] if key == restriction else [] for key in ("orders.ship", "jobs.traceability")}
        with engine.begin() as db:
            db.execute(text("INSERT INTO system_config(key,value) VALUES('rbac_permissions',:value)"),
                       {"value": json.dumps({"action_access": rights})})
    assert pack(client).status_code == client.delete("/api/serials/W-01/pack").status_code == 403


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_two_packers_one_place(native_engine, monkeypatch):
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService
    from tests.test_contracts.test_serial_sequences import seed_order
    monkeypatch.setattr(registry, "get_provider", lambda name: EducationPolicyService() if name == "EducationPolicyProvider" else None)
    bootstrap_database(native_engine)
    with native_engine.begin() as db:
        db.exec_driver_sql("INSERT INTO groups(id,name,is_org) VALUES(1,'Packing',true)")
        db.exec_driver_sql("INSERT INTO users(id,username,password_hash,role,is_active) VALUES(1,'packer','x','admin',true)")
        db.exec_driver_sql("INSERT INTO jobs(id,item_name,status,charged_to_org_id) VALUES(1,'Widget','completed',1)")
        seed_order(db)
        db.exec_driver_sql("INSERT INTO product_components(product_id,model_id,quantity_needed) VALUES(11,14,1)")
        db.exec_driver_sql("""INSERT INTO serial_sequences(id,name,scope_kind,prefix,date_part,pad,next_value,reset,period_key,active)
            VALUES(1,'Pieces','all','','',2,3,'never','',true)""")
        db.exec_driver_sql("""INSERT INTO piece_serials(serial,org_id,sequence_id,job_id,attempt,piece_index,model_id)
            VALUES('01',1,1,1,0,1,14),('02',1,1,1,0,2,14)""")
    gate = Barrier(2)
    def attempt(serial):
        with Session(native_engine) as db:
            gate.wait(timeout=10)
            try:
                pack_piece(db, {"id":1,"role":"admin","group_id":None}, serial, 1, 12)
                return 200
            except HTTPException as exc:
                return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, ["01","02"])) == [200,409]
    with native_engine.connect() as db:
        assert db.exec_driver_sql("SELECT count(*) FROM piece_serials WHERE packed_order_id=12").scalar_one() == 1


def test_mixed_scheduled_and_hand_confirmed_lines(packing):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("""INSERT INTO order_production_items
            (order_item_id,order_id,product_id,ordered_quantity,mode,confirmed_quantity)
            VALUES(23,22,11,1,'printed',0),(24,22,11,2,'historical',2)""")
        db.exec_driver_sql("INSERT INTO order_production_components(order_item_id,model_id,pieces_per_unit) VALUES(23,14,1)")
        db.exec_driver_sql("UPDATE piece_serials SET order_item_id=NULL,product_id=NULL")
    for serial, line, needed in [("W-01", 23, 1), ("W-02", 24, 2)]:
        response = pack(client, serial, 22)
        assert response.status_code == 200, response.text
        assert (response.json()["packed"]["order_item_id"], response.json()["pieces_needed"]) == (line, needed)


def test_componentless_line_accepts_only_its_own_pieces(packing):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("DELETE FROM product_components WHERE product_id=11")
        db.exec_driver_sql("UPDATE piece_serials SET order_item_id=NULL, product_id=NULL WHERE serial='W-02'")
    assert pack(client, "W-02").status_code == 409
    response = pack(client)
    assert response.status_code == 200, response.text
    assert response.json()["pieces_needed"] == 1
    item, = client.get("/api/orders/12").json()["items"]
    assert (item["packed_count"], item["pieces_needed"]) == (1, 1)
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE piece_serials SET order_item_id=13,product_id=11 WHERE serial='W-02'")
    assert pack(client, "W-02").status_code == 409


def test_componentless_line_with_null_quantity_needs_zero_pieces(packing):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("DELETE FROM product_components WHERE product_id=11")
        db.exec_driver_sql("UPDATE order_items SET quantity=NULL WHERE id=13")
    item, = client.get("/api/orders/12").json()["items"]
    assert item["quantity"] == 1  # Legacy display default
    assert item["pieces_needed"] == 0


@pytest.mark.parametrize("packed,quantity,status", [(6, 5, 200), (6, 3, 200), (6, 2, 409), (3, 2, 200)])
def test_edit_uses_proposed_model_capacity(packing, packed, quantity, status):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE order_items SET quantity=3 WHERE id=23")
        db.exec_driver_sql("UPDATE product_components SET quantity_needed=2")
        for index in range(packed):
            db.execute(text("""INSERT INTO piece_serials
                (serial,org_id,sequence_id,job_id,attempt,piece_index,model_id,packed_order_id,packed_order_item_id)
                SELECT :serial,org_id,sequence_id,job_id,attempt,:idx,model_id,22,23
                FROM piece_serials WHERE serial='W-01'"""), {"serial": f"stock-{index}", "idx": 3 + index})
    response = client.patch("/api/orders/22/items/23", json={"quantity": quantity})
    assert response.status_code == status, response.text
    expected = quantity if status == 200 else 3
    item = next(i for i in client.get("/api/orders/22").json()["items"] if i["id"] == 23)
    assert (item["quantity"], item["pieces_needed"]) == (expected, expected * 2)


def test_packed_count_includes_unreadable_job(packing):
    client, engine, user, _ = packing
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE piece_serials SET packed_order_id=12,packed_order_item_id=13")
        db.exec_driver_sql("UPDATE jobs SET charged_to_org_id=1,print_file_id=NULL WHERE id=2")
        db.exec_driver_sql("UPDATE piece_serials SET job_id=2 WHERE serial='W-02'")
        db.exec_driver_sql("INSERT INTO controlled_audiences(id,name) VALUES(80,'Restricted')")
        db.exec_driver_sql("""INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at)
            VALUES(2,'Restricted',80,'Lab',7,'Fixture',CURRENT_TIMESTAMP)""")
        db.execute(text("INSERT INTO system_config(key,value) VALUES('rbac_permissions',:config)"),
                   {"config": json.dumps({"action_access": {"jobs.traceability": ["viewer"]}})})
    user.update(role="viewer", group_id=1)
    item, = client.get("/api/orders/12").json()["items"]
    assert (item["packed_serials"], item["packed_count"]) == (["W-01"], 2)


def test_cross_org_order_references_hidden_from_platform_reader(packing):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE orders SET org_id=2 WHERE id=12")
        db.exec_driver_sql("UPDATE piece_serials SET packed_order_id=32 WHERE serial='W-01'")
    lookup = client.get("/api/serials/W-01?details=true").json()
    assert lookup["packed"] == {"packed": True}
    assert "order_id" not in lookup and "order_number" not in lookup
    assert pack(client, order=22).json()["detail"] == "This piece is already packed."


def test_unnumbered_order_tag_caption(packing, monkeypatch):
    from modules.inventory import label_render
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE orders SET order_number=NULL WHERE id=12")
    draw = label_render.draw_label
    captions = []
    def capture(layout, values, payload):
        for box in layout.elements:
            if box.type == "text":
                captions.append(label_render.TOKEN.sub(lambda m: values[m[1]], box.template))
        return draw(layout, values, payload)
    monkeypatch.setattr(label_render, "draw_label", capture)
    assert client.get("/api/orders/12/tag").status_code == 200
    assert captions == ["ODIN-ORDER-12"]


def test_packing_reference_requires_traceability_action_and_order_read(packing):
    client, _, user, _ = packing
    path = "/api/orders/packing-reference"
    user.update(role="viewer", group_id=1)
    assert client.get(path, params={"order_id": 12}).status_code == 403
    user.update(role="operator", _auth_kind="user_api_token", _token_scopes=["read:jobs"])
    assert client.get(path, params={"order_id": 12}).status_code == 403
    user.update(_token_scopes=["read"])
    assert client.get(path, params={"order_id": 32}).status_code == 404
    assert client.get(path, params={"order_id": 12}).json() == {"id": 12, "order_number": "Original"}


@pytest.mark.parametrize("has_models", [True, False])
def test_reduction_checks_each_model_or_componentless_total(packing, has_models):
    client, engine, *_ = packing
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE order_items SET quantity=3 WHERE id=23")
        db.exec_driver_sql("UPDATE piece_serials SET packed_order_id=22,packed_order_item_id=23")
        db.exec_driver_sql("INSERT INTO models(id,name,org_id) VALUES(15,'Base',1)")
        if has_models:
            db.exec_driver_sql("INSERT INTO product_components(product_id,model_id,quantity_needed) VALUES(11,15,1)")
        else:
            db.exec_driver_sql("DELETE FROM product_components")
            db.exec_driver_sql("UPDATE piece_serials SET model_id=15 WHERE serial='W-02'")
    path = "/api/orders/22/items/23"
    assert client.patch(path, json={"quantity": 1}).status_code == 409
    assert client.patch(path, json={"quantity": 2}).status_code == 200
