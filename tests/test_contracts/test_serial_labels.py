"""Serial label storage, access, field projection, and printable files."""
from importlib import import_module
from io import BytesIO

import pytest
from PIL import Image
from pypdf import PdfReader
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.config import settings
from modules.inventory.label_layout import PIECE_FIELDS, builtin_layout
from modules.inventory.label_render import piece_qr_payload, piece_values
from modules.inventory.routes.label_designs import router as spools
from modules.inventory.routes.serial_labels import router as pieces
from modules.jobs.serial_records import find_piece, piece_record
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_label_designs import box, layout
from tests.test_contracts.test_serial_sequences import capture, create, farm, seed_order
from tests.test_contracts.test_traceability import world

BASE = "/api/serials/labels"
SPOOL = "/api/spools/labels"
DRAW = {"job_id": 1, "design_id": "serial"}


@pytest.fixture
def labels(farm, monkeypatch):
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService
    original = registry.get_provider
    monkeypatch.setattr(registry, "get_provider", lambda name: EducationPolicyService() if name == "EducationPolicyProvider" else original(name))
    client, engine, user, license = farm
    client.app.include_router(pieces, prefix="/api")
    client.app.include_router(spools, prefix="/api")
    create(client)
    with engine.begin() as db:
        seed_order(db)
        db.execute(text("UPDATE groups SET is_org=TRUE"))
        db.execute(text("UPDATE jobs SET quantity_on_bed=2, actual_end='2026-12-04 02:00:00' WHERE id=1"))
        db.execute(text("INSERT INTO system_config(key,value) VALUES ('farm_timezone','\"America/New_York\"')"))
    capture(engine)
    return farm


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_existing_design(native_engine):
    old = import_module("core.schema.migrations.077_label_designs")
    new = import_module("core.schema.migrations.083_label_subject")
    with native_engine.begin() as c:
        old.apply(c)
        c.execute(text("INSERT INTO label_designs(name,spec) VALUES ('Existing','{}')"))
        new.apply(c)
        new.apply(c)
        assert c.execute(text("SELECT name,subject FROM label_designs")).one() == ("Existing", "spool")
    # A restored database may already contain the expanded table without its ledger entries.
    from core.schema import bootstrap_database
    assert new.MIGRATION_ID in bootstrap_database(native_engine)["applied"]
    assert bootstrap_database(native_engine)["applied"] == []
    with native_engine.connect() as c:
        assert c.execute(text("SELECT name,subject FROM label_designs")).one() == ("Existing", "spool")


def test_subjects_validation_preview_and_crud(labels):
    client, engine, user, _ = labels
    user.update(group_id=1)
    catalogue = client.get(BASE + "/designs").json()
    serial, = catalogue["designs"]
    assert serial["id"] == "serial" and not serial["editable"] and serial["max_labels_per_request"] > 0
    assert serial["spec"] == builtin_layout("serial").model_dump()
    assert catalogue["fields"] == list(PIECE_FIELDS)
    spec = layout(box("text", template=" ".join("{" + f + "}" for f in PIECE_FIELDS)))
    payload = {"org_id": 1, "name": "Print", "spec": spec}
    assert client.post(BASE + "/designs", json=payload | {"org_id": None}).status_code == 404
    for invalid in (box("swatch"), box("text", template="{spool.qr_code}"), box("text", template="{product.custom.kind}")):
        assert client.post(BASE + "/preview", json=layout(invalid)).status_code == 422
        assert client.post(BASE + "/designs", json=payload | {"spec": layout(invalid)}).status_code == 422
    assert client.post(SPOOL + "/designs", json=payload).status_code == 422
    for query in ("", "?serial=W-01"):
        preview = client.post(BASE + "/preview" + query, json=spec)
        assert preview.status_code == 200, preview.text
        assert preview.headers["content-type"] == "image/png"
    saved = client.post(BASE + "/designs", json=payload)
    assert saved.status_code == 201, saved.text
    pid = saved.json()["id"]
    spool = client.post(SPOOL + "/designs", json=payload | {"name": "Spool", "spec": layout()}).json()["id"]
    for base, wrong in [(SPOOL, pid), (BASE, spool)]:
        assert wrong not in [d["id"] for d in client.get(base + "/designs").json()["designs"]]
        assert client.put(base + "/designs/" + wrong, json={"name": "No", "spec": layout()}).status_code == 404
        assert client.delete(base + "/designs/" + wrong).status_code == 404
        assert client.get(base + "/render", params=DRAW | {"design_id": wrong, "spool_ids": "1"}).status_code == 404
    assert client.put(BASE + "/designs/" + pid, json={"name": "Parts", "spec": spec}).status_code == 200
    assert client.delete(BASE + "/designs/serial").status_code == 403
    assert client.delete(BASE + "/designs/" + pid).status_code == 204
    with engine.connect() as db:
        actions = set(db.execute(text("SELECT action FROM audit_logs")).scalars())
        assert {"label_design.created", "label_design.updated", "label_design.deleted"} <= actions


def test_real_piece_and_hidden_fields(labels, monkeypatch):
    client, engine, user, _ = labels
    with engine.begin() as db:
        db.execute(text("UPDATE products SET sku='BR-7'"))
        db.execute(text("UPDATE orders SET order_number='O-123'"))
    def values():
        with Session(engine) as db:
            piece, job = find_piece(db, user, "W-02")
            return piece_values(piece_record(db, user, piece, job, details=True))
    assert values() == {"piece.serial":"W-02", "piece.index":"2", "piece.count":"2", "job.id":"1", "job.name":"Widget",
                        "job.completed_at":"2026-12-03", "printer.name":"P1", "model.name":"Bracket", "product.name":"Bracket",
                        "product.sku":"BR-7", "order.number":"O-123"}
    assert client.get("/api/serials/W-02?details=true").json()["piece_count"] == 2
    user.update(group_id=1, role="operator", _auth_kind="user_api_token", _token_scopes=["read:jobs"])
    projected = values()
    assert all(projected[k] == "" for k in ("model.name", "product.name", "product.sku", "order.number"))
    from modules.inventory import label_render
    paint = label_render.draw_label
    printed = []
    def observe(layout, fields, payload):
        printed.append(fields)
        return paint(layout, fields, payload)
    monkeypatch.setattr(label_render, "draw_label", observe)
    assert client.get(BASE + "/render", params=DRAW | {"serials": "W-02"}).status_code == 200
    assert printed == [projected]
    monkeypatch.setattr(settings, "odin_public_url", "")
    assert piece_qr_payload("W-02", "code") == "W-02"
    with pytest.raises(ValueError, match="public address"):
        piece_qr_payload("W-02", "page")
    monkeypatch.setattr(settings, "odin_public_url", "https://farm.example/")
    assert piece_qr_payload("W-02", "page") == "https://farm.example/serials/W-02"


def test_print_selection_permissions_and_budget(labels, monkeypatch):
    client, engine, user, license = labels
    user.update(group_id=1, role="operator", _auth_kind="user_api_token", _token_scopes=["read:jobs"])
    def render(**kwargs):
        return client.get(BASE + "/render", params=DRAW | kwargs)
    assert client.get(BASE + "/designs").status_code == 200
    img = render()
    assert img.headers["x-page-count"] == "2"
    assert Image.open(BytesIO(img.content)).n_frames == 2
    assert "no-store" in img.headers["cache-control"] and "serial-labels.png" in img.headers["content-disposition"]
    pdf = render(format="pdf", serials="W-02")
    assert len(PdfReader(BytesIO(pdf.content)).pages) == 1
    assert render(page=2).headers["x-page-count"] == "2"
    assert render(serials="UNKNOWN").status_code == 404
    assert render(job_id=2).status_code == 404
    assert render(attempt=9, serials="W-02").status_code == 404
    assert render(serials=",".join(["W-01"]*201)).status_code == 422
    monkeypatch.setattr("modules.inventory.label_render.MAX_RENDER_PIXELS", 1)
    assert render().status_code == 422
    assert client.post(BASE + "/preview", json=layout()).status_code == 403
    user.update(role="admin", group_id=None)
    assert not client.get(BASE + "/designs").json()["can_share"]
    user.update(group_id=1)
    draft = {"name": "Test", "spec": layout()}
    assert client.post(BASE + "/designs", json=draft | {"org_id": 1}).status_code == 403
    assert client.put(BASE + "/designs/serial", json=draft).status_code == 403
    assert client.delete(BASE + "/designs/serial").status_code == 403
    assert client.post(BASE + "/preview", json=layout()).status_code == 403
    user.update(role="operator", _token_scopes=["write:jobs"])
    assert client.post(BASE + "/preview", json=layout()).status_code == 403
    user.update(role="viewer", _token_scopes=["read:jobs"])
    assert client.get(BASE + "/designs").status_code == 403 and render().status_code == 403
    user.update(role="admin", _token_scopes=["read","write"])
    license.has_feature.return_value = False
    for method, path in [("GET","/designs"), ("GET","/render"), ("POST","/designs"), ("PUT","/designs/1"),
                         ("DELETE","/designs/1"), ("POST","/preview")]:
        assert client.request(method, BASE+path, params=DRAW).status_code == 403
    assert client.get(SPOOL + "/designs").status_code == 200
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM audit_logs WHERE action='serial_numbers.read'")).scalar() == 3


def test_large_attempt_and_cross_job_subset(labels):
    client, engine, user, _ = labels
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET quantity_on_bed=201,charged_to_org_id=1 WHERE id=2"))
    capture(engine, 2)
    user.update(role="operator", group_id=1)
    pieces = client.get("/api/jobs/2/serials").json()["serials"]
    assert len(pieces) == 201
    assert client.get(BASE + "/render", params=DRAW | {"job_id":2}).status_code == 422
    assert client.get(BASE + "/render", params=DRAW | {"serials":pieces[0]}).status_code == 404
    result = client.get(BASE + "/render", params=DRAW | {"job_id":2, "serials":pieces[-1]})
    assert result.status_code == 200 and result.headers["x-page-count"] == "1"


def test_grouped_order_output_respects_job_and_attempt(labels):
    from modules.orders.routes.orders_crud import router
    client, engine, user, _ = labels
    client.app.include_router(router, prefix="/api")
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET charged_to_org_id=1,order_item_id=13 WHERE id=2"))
    capture(engine, 2)
    item, = client.get("/api/orders/12").json()["items"]
    assert item["serial_groups"] == [{"job_id":1, "attempt":0, "serials":["W-01","W-02"]},
                                     {"job_id":2, "attempt":0, "serials":["W-03"]}]
    assert item["serials"] == ["W-01","W-02","W-03"]
    user.update(group_id=1, role="viewer")
    item, = client.get("/api/orders/12").json()["items"]
    assert "serials" not in item and "serial_groups" not in item


def test_render_trims_serial_selection_and_rejects_empty_entries(labels):
    client, *_ = labels
    for selection, status in [("W-01, W-02", 200), ("W-01, ", 404), ("", 404)]:
        assert client.get(BASE + "/render", params=DRAW | {"serials": selection}).status_code == status


def test_superadmin_render_uses_job_owner_for_designs(labels):
    client, _, user, _ = labels
    assert user["group_id"] is None
    for owner, status in [(None, 200), (1, 200), (2, 404)]:
        saved = client.post(BASE + "/designs", json={"org_id": owner, "name": f"Owner {owner}", "spec": layout()})
        assert saved.status_code == 201
        assert client.get(BASE + "/render", params=DRAW | {"design_id": saved.json()["id"]}).status_code == status


@pytest.mark.parametrize("product,model", [("Widget", "Bracket"), (None, "Bracket"), (None, None)])
def test_builtin_piece_captions(product, model):
    from modules.inventory.label_render import piece_image, px
    design = builtin_layout("serial")
    image = piece_image(design, {"serial": "W-01", "product_name": product, "model_name": model})
    captions = [box for box in design.elements if box.type == "text"]
    assert [box.template for box in captions] == ["{piece.serial}", "{product.name}", "{model.name}"]
    bottom = 0
    for box, visible in zip(captions, [True, bool(product), bool(model)]):
        assert bottom <= box.y
        bottom = box.y + box.height
        assert bottom <= design.page.height
        tile = image.crop((px(box.x), px(box.y), px(box.x + box.width), px(bottom)))
        assert (tile.convert("L").getextrema()[0] < 255) == visible


def test_page_qr_encodes_one_path_segment(monkeypatch):
    monkeypatch.setattr(settings, "odin_public_url", "https://farm.example")
    assert piece_qr_payload("W._01", "page") == "https://farm.example/serials/W._01"
    assert piece_qr_payload("W._01#2", "page") == "https://farm.example/serials/W._01%232"
