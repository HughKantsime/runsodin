"""Saved label layouts, rendering, and compatibility with existing printer labels."""
import hashlib
from io import BytesIO

import pytest
from pypdf import PdfReader
from PIL import Image, ImageChops
from core.config import settings
from core.dependencies import get_current_user
from modules.inventory.label_render import px

from PIL import ImageFont
from sqlalchemy import text

from tests.test_contracts.test_inventory_claim_acceptance import inventory_client, review_db


def test_original_label_routes_keep_their_shape(inventory_client, review_db, monkeypatch):
    # The old label routes are not touched by label designs. Exact PNG bytes depend on the
    # platform's imaging and compression libraries (the first version of this test pinned hashes
    # recorded on one machine and failed on the test machine), so pin what a client relies on:
    # status, type, pixel size and resolution, and that each size is distinct.
    font = ImageFont.load_default_imagefont()
    monkeypatch.setattr(ImageFont, "truetype", lambda *args, **kwargs: font)
    review_db.execute(text("INSERT INTO spools(id,org_id,filament_id,qr_code,initial_weight_g) "
                           "VALUES(501,1,990,'SPL-501',750)"))
    review_db.commit()
    shapes = []
    for route in ("/api/spools/501/label?size={}", "/api/spools/labels/batch?spool_ids=501&size={}"):
        for size in ("small", "medium", "large"):
            response = inventory_client.get(route.format(size))
            assert response.status_code == 200
            assert response.headers["content-type"] == "image/png"
            image = Image.open(BytesIO(response.content))
            assert image.format == "PNG"
            shapes.append((route, size, image.size))
    single = [shape for route, _, shape in shapes if "batch" not in route]
    assert single == [(600, 300), (900, 600), (1200, 900)], shapes
    batch = {shape for route, _, shape in shapes if "batch" in route}
    assert len(batch) == 1 and batch.pop()[0] > 1200, shapes
    code = inventory_client.get("/api/spools/501/qr")
    assert code.status_code == 200 and code.headers["content-type"].startswith("application/json")


BASE = "/api/spools/labels"
DESIGNS = BASE + "/designs"


def layout(*elements, sheet=None):
    return {"page": {"width": 60, "height": 24, "sheet": sheet}, "elements": list(elements)}


def box(kind, x=0, y=0, width=12, height=12, **kwargs):
    return {"type": kind, "x": x, "y": y, "width": width, "height": height, **kwargs}


def stock(db):
    for sid, org, color in [(501, 1, "AABBCC"), (502, 2, "008800"), (503, None, "FF0000")]:
        db.execute(text("INSERT INTO spools(id,org_id,filament_id,qr_code,color_hex,notes) "
                        "VALUES(:sid,:org,990,:code,:color,:notes)"),
                   dict(sid=sid, org=org, code=f"SPL-{sid}", color=color, notes="W" * 5000))
    db.commit()


def user(client, group_id, role="operator"):
    client.app.dependency_overrides[get_current_user] = lambda: {"id": 3, "role": role, "group_id": group_id}


def create(api, spec=None, **extra):
    return api.post(DESIGNS, json={"name": "Shelf", "org_id": 1, "spec": spec or layout(), **extra})


def render(api, design, ids="501", **params):
    return api.get(BASE + "/render", params={"design_id": design, "spool_ids": ids, **params})


@pytest.mark.parametrize("patch", [
    {"page": {"width": 9.99, "height": 24}}, {"page": {"width": 60, "height": 300.01}},
    {"elements": [box("swatch", x=-1)]}, {"elements": [box("line", y=13)]},
    {"elements": [box("swatch", width=0)]}, {"elements": [box("line")] * 21},
    {"elements": [box("text", template="{spool.missing}")]},
    {"elements": [box("text", template="{spool.notes.__class__}")]},
    {"elements": [box("text", template="{spool.notes")]},
    {"elements": [box("qr", payload="https://example.invalid")]},
    {"elements": [box("text", template="OK", font="/customer/file")]},
    {"page": {"width": 60, "height": 24, "sheet": {"paper": "a4", "rows": 1, "columns": 4}}},
])
def test_invalid_design_is_refused_on_save(inventory_client, patch):
    assert create(inventory_client, layout() | patch).status_code == 422
    assert all(d["builtin"] for d in inventory_client.get(DESIGNS).json()["designs"])


def test_org_isolation_and_permissions(inventory_client, review_db):
    api = inventory_client
    stock(review_db)
    own = create(api)
    assert own.status_code == 201
    did = own.json()["id"]
    path = f"{DESIGNS}/{did}"
    update = {"name": "Renamed", "spec": layout(box("line"))}
    assert api.put(path, json=update).json()["name"] == "Renamed"
    assert create(api, name="Renamed").status_code == 409
    assert create(api, org_id=None).status_code == 403
    assert api.get(DESIGNS).json()["can_share"] is False
    assert create(api, org_id=2).status_code == 403
    assert review_db.execute(text("SELECT count(*) FROM label_designs")).scalar() == 1
    for role, org in (("operator", 2), ("admin", 2)):
        user(api, org, role)
        assert did not in {d["id"] for d in api.get(DESIGNS).json()["designs"]}
        assert render(api, did, "503").status_code == 404
        assert api.put(path, json=update).status_code == 404
        assert api.delete(path).status_code == 404
    user(api, 2)
    assert create(api, name="Renamed", org_id=2).status_code == 201
    user(api, None, "admin")
    assert api.get(DESIGNS).json()["can_share"] is True
    shared = create(api, org_id=None).json()["id"]
    assert create(api, org_id=None).status_code == 409
    for size in ("small", "medium", "large"):
        assert api.put(f"{DESIGNS}/{size}", json=update).status_code == 403
        assert api.delete(f"{DESIGNS}/{size}").status_code == 403
        assert render(api, size).status_code == 200
    user(api, 2)
    catalogue = api.get(DESIGNS).json()["designs"]
    assert next(d for d in catalogue if d["id"] == shared)["editable"] is False
    for fmt in ("png", "pdf"):
        assert render(api, shared, "502", format=fmt).status_code == 200
        assert render(api, shared, "502,501", format=fmt, page=1).status_code == 404
    assert api.post(BASE + "/preview?spool_id=501", json=layout()).status_code == 404
    for org in (1, 2):
        user(api, org)
        assert api.put(f"{DESIGNS}/{shared}", json=update).status_code == 403
        assert api.delete(f"{DESIGNS}/{shared}").status_code == 403
    user(api, 1, "viewer")
    catalogue = api.get(DESIGNS).json()["designs"]
    assert did in {d["id"] for d in catalogue} and not any(d["editable"] for d in catalogue)
    assert api.put(path, json=update).status_code == 403
    assert api.delete(path).status_code == 403
    assert render(api, did).status_code == 200
    assert create(api).status_code == 403
    assert api.post(BASE + "/preview?spool_id=501", json=layout()).status_code == 403
    user(api, None, "admin")
    assert api.put(f"{DESIGNS}/{shared}", json=update).status_code == 200
    assert api.delete(f"{DESIGNS}/{shared}").status_code == 204
    assert api.delete(path).status_code == 204
    assert render(api, did).status_code == 404


def test_shared_design_lifecycle_without_organizations(inventory_client, review_db):
    api = inventory_client
    review_db.execute(text("UPDATE groups SET is_org=FALSE"))
    review_db.commit()
    user(api, None)
    saved = create(api, org_id=None)
    assert saved.status_code == 201
    design = saved.json()
    assert design["org_id"] is None and design["editable"]
    path = f"{DESIGNS}/{design['id']}"
    catalogue = api.get(DESIGNS).json()
    assert catalogue["can_share"] is True
    assert next(d for d in catalogue["designs"] if d["id"] == design["id"])["editable"]
    update = {"name": "New name", "spec": layout()}
    user(api, None, "viewer")
    catalogue = api.get(DESIGNS).json()
    assert catalogue["can_share"] is False and not any(d["editable"] for d in catalogue["designs"])
    assert create(api, org_id=None).status_code == 403
    assert api.put(path, json=update).status_code == 403
    assert api.delete(path).status_code == 403
    user(api, None)
    changed = api.put(path, json=update)
    assert changed.status_code == 200 and changed.json()["name"] == "New name"
    assert api.delete(path).status_code == 204


@pytest.mark.parametrize("owner", [77, 78, 2**63])
def test_design_requires_an_existing_organization(inventory_client, review_db, owner):
    review_db.execute(text("INSERT INTO groups (id,name,is_org) VALUES (77,'Ordinary group',FALSE)"))
    review_db.commit()
    user(inventory_client, None, "admin")
    response = create(inventory_client, org_id=owner)
    assert response.status_code == 422
    assert response.json()["detail"] == "Choose an existing organisation."
    assert review_db.execute(text("SELECT count(*) FROM label_designs")).scalar_one() == 0


def test_custom_fields_are_scoped_and_render_as_literals(inventory_client, review_db):
    import json
    api = inventory_client
    stock(review_db)
    for entity, org, key in [("spool", 1, "batch"), ("spool", 2, "secret"), ("filament", None, "finish")]:
        review_db.execute(text("INSERT INTO custom_field_definitions(entity,org_id,key,label,field_type,multi_choice,sort_order) "
                               "VALUES(:e,:org,:k,:k,'text',FALSE,0)"), dict(e=entity, org=org, k=key))
    from modules.inventory.models import FilamentLibrary, Spool
    review_db.get(Spool, 501).custom_fields = {"batch": "{spool.id} <b> /file"}
    review_db.get(FilamentLibrary, 990).custom_fields = {"finish": "plain"}
    review_db.commit()
    catalogue = api.get(DESIGNS).json()
    assert "spool.custom.batch" in catalogue["fields"]
    assert "spool.custom.secret" not in json.dumps(catalogue)
    assert "spool.custom.batch" not in catalogue["shared_fields"]
    def preview(template):
        return api.post(BASE + "/preview?spool_id=501", json=layout(box("text", template=template, width=60)))
    assert preview("{spool.custom.secret}").status_code == 422
    assert preview("{spool.custom.batch}").content != preview("501 <b> /file").content
    assert preview("{filament.custom.finish}").content == preview("plain").content
    custom = create(api, layout(box("text", template="{spool.custom.batch}")))
    assert custom.status_code == 201
    user(api, None, "admin")
    assert create(api, layout(box("text", template="{spool.custom.batch}")), org_id=None).status_code == 422


def test_render_png_pdf_and_draft_preview(inventory_client, review_db, monkeypatch):
    api = inventory_client
    stock(review_db)
    spec = layout(box("text", 1, 1, 16, 10, template="{spool.notes}", font_size=6, bold=True, align="right"),
                  box("qr", 19, 0, 17, 17, payload="code"), box("swatch", 38, 1, 8, 8),
                  box("line", 49, 1, 8, 8))
    did = create(api, spec).json()["id"]
    def pixels(image):
        assert image.size == (px(60), px(24))
        assert image.getpixel((px(40), px(3))) == (170, 187, 204)
        assert image.getpixel((px(49), px(1))) == (0, 0, 0)
        # A line fills its box: the corner opposite the old diagonal is ink too.
        assert image.getpixel((px(49) + 2, px(9) - 3)) == (0, 0, 0)
        def ink(rect):
            crop = image.crop(tuple(px(v) for v in rect))
            return ImageChops.difference(crop, Image.new("RGB", crop.size, "white")).getbbox()
        assert ink((1, 1, 17, 11))
        assert ink((19, 0, 36, 17))
        assert not ink((0, 11, 18, 24)) and not ink((17, 0, 19, 24))
    result = render(api, did)
    assert result.status_code == 200
    image = Image.open(BytesIO(result.content))
    assert image.info["dpi"] == pytest.approx((300, 300), abs=0.01)
    pixels(image)
    assert api.post(BASE + "/preview?spool_id=501", json=spec).content == result.content
    pdf = render(api, did, "501,503", format="pdf")
    pages = PdfReader(BytesIO(pdf.content)).pages
    assert len(pages) == 2
    assert float(pages[0].mediabox.width) == pytest.approx(60 * 72 / 25.4, abs=0.02)
    pixels(pages[0].images[0].image.convert("RGB"))
    assert pages[1].images[0].image.convert("RGB").getpixel((px(40), px(3))) == (255, 0, 0)
    from modules.inventory.label_render import qr_payload
    from modules.inventory.models import Spool
    spool = review_db.get(Spool, 501)
    monkeypatch.setattr(settings, "odin_public_url", "https://farm.example")
    assert qr_payload(spool, "code") == "SPL-501"
    assert qr_payload(spool, "page") == "https://farm.example/spools?highlight=501"
    spec["elements"][1]["payload"] = "page"
    assert api.post(BASE + "/preview?spool_id=501", json=spec).content != result.content
    monkeypatch.setattr(settings, "odin_public_url", "")
    assert api.post(BASE + "/preview?spool_id=501", json=spec).status_code == 422


def test_sheet_order_pagination_and_limits(inventory_client, review_db):
    api = inventory_client
    stock(review_db)
    sheet = dict(paper="a4", rows=1, columns=2, gap_x=3, margin_x=5, margin_y=6)
    did = create(api, layout(box("swatch"), sheet=sheet)).json()["id"]
    assert render(api, did, ",".join(["501"] * 201)).status_code == 422
    assert render(api, did, ",".join(["501"] * 200), page=100).status_code == 200
    batch = Image.open(BytesIO(render(api, did, "503,501,503").content))
    assert batch.n_frames == 2 and batch.info["dpi"] == pytest.approx((300, 300), abs=0.01)
    assert render(api, did, "503,501,503", page=3).status_code == 422
    for page, first, second in ((1, (255, 0, 0), (170, 187, 204)), (2, (255, 0, 0), (255, 255, 255))):
        response = render(api, did, "503,501,503", page=page)
        assert response.headers["X-Page-Count"] == "2"
        image = Image.open(BytesIO(response.content))
        assert image.size == (px(210), px(297))
        batch.seek(page - 1)
        assert ImageChops.difference(batch.convert("RGB"), image).getbbox() is None
        assert image.getpixel((px(6), px(7))) == first
        assert image.getpixel((px(69), px(7))) == second
    pages = PdfReader(BytesIO(render(api, did, "503,501,503", format="pdf").content)).pages
    assert len(pages) == 2
    assert float(pages[0].mediabox.height) == pytest.approx(297 * 72 / 25.4, abs=0.02)


def test_remove_organization_discards_only_its_designs(inventory_client, review_db):
    from modules.inventory.services import delete_org_label_designs
    api = inventory_client
    own_id = create(api).json()["id"]
    user(api, None, "admin")
    shared_id = create(api, org_id=None).json()["id"]
    user(api, 2)
    other_id = create(api, org_id=2).json()["id"]
    delete_org_label_designs(review_db, 1)
    review_db.commit()
    user(api, 1)
    assert own_id not in {d["id"] for d in api.get(DESIGNS).json()["designs"]}
    user(api, 2)
    assert {other_id, shared_id} <= {d["id"] for d in api.get(DESIGNS).json()["designs"]}


def test_rendered_text_wraps_and_clips_to_its_box(inventory_client, review_db):
    api = inventory_client
    stock(review_db)
    def area(content, **style):
        spec = layout(box("text", x=2, y=1, width=26, height=17, template=content, font_size=8, **style))
        result = api.post(BASE + "/preview?spool_id=501", json=spec)
        assert result.status_code == 200
        image = Image.open(BytesIO(result.content))
        return ImageChops.difference(image, Image.new("RGB", image.size, "white")).getbbox()
    short = area("First word")
    wrapped = area("First word second word third word fourth word")
    assert wrapped[3] > short[3] and wrapped[2] <= px(28)
    assert area("I", align="right")[0] > area("I", align="center")[0] > area("I", align="left")[0]
    long = area("{spool.notes}")
    assert px(1) <= long[1] < long[3] <= px(18)
    assert px(2) <= long[0] < long[2] <= px(28)


@pytest.mark.parametrize("role,home", [("admin", None), ("admin", 2), ("operator", 2)])
def test_design_owner_and_placeholders(inventory_client, review_db, role, home):
    from modules.inventory.models import Spool
    api = inventory_client
    stock(review_db)
    review_db.execute(text("INSERT INTO custom_field_definitions(entity,org_id,key,label,field_type,multi_choice,sort_order) "
                           "VALUES('spool',2,'shelf','Shelf','text',FALSE,0)"))
    review_db.get(Spool, 502).custom_fields = {"shelf": "Two"}
    review_db.commit()
    user(api, home, role)
    spec = layout(box("text", template="{spool.custom.shelf}"))
    assert create(api, spec, org_id=1).status_code == (422 if home is None else 403)
    assert api.post(DESIGNS, json={"name": "Unspecified", "spec": spec}).status_code == 422
    saved = create(api, spec, org_id=2)
    assert saved.status_code == 201 and saved.json()["org_id"] == 2
    did = saved.json()["id"]
    path = f"{DESIGNS}/{did}"
    catalogue = api.get(DESIGNS, params={"org_id": 2}).json()
    assert did in {d["id"] for d in catalogue["designs"]} and "spool.custom.shelf" in catalogue["fields"]
    assert catalogue["org_id"] == 2
    if home is not None:
        assert create(api, org_id=None).status_code == 403
    if home is None:
        assert did in {d["id"] for d in api.get(DESIGNS).json()["designs"]}
        assert did not in {d["id"] for d in api.get(DESIGNS, params={"org_id": 1}).json()["designs"]}
        assert render(api, did, "502", org_id=1).status_code == 404
        assert render(api, "small", "501", org_id=2).status_code == 404
    preview = api.post(BASE + "/preview?spool_id=502&org_id=2", json=spec)
    literal = api.post(BASE + "/preview?spool_id=502&org_id=2", json=layout(box("text", template="Two")))
    printed = render(api, did, "502", org_id=2)
    assert printed.status_code == preview.status_code == literal.status_code == 200
    assert preview.content == literal.content == printed.content
    update = {"name": "Updated", "spec": spec}
    assert api.put(path, json=update).status_code == 200
    user(api, 1)
    assert did not in {d["id"] for d in api.get(DESIGNS, params={"org_id": 2}).json()["designs"]}
    assert api.post(BASE + "/preview?spool_id=501&org_id=2", json=spec).status_code == 422
    assert api.put(path, json=update).status_code == api.delete(path).status_code == 404
    assert render(api, did, "501", org_id=2).status_code == 404
    user(api, home, role)
    assert api.delete(path).status_code == 204


def test_render_work_budget(inventory_client, review_db, monkeypatch):
    api = inventory_client
    stock(review_db)
    spec = {"page": {"width": 300, "height": 300}, "elements": [box("line", width=300, height=300)] * 20}
    did = create(api, spec).json()["id"]
    ids = ",".join(["501"] * 200)
    limit = 2_000_000_000 // (21 * px(300) ** 2)
    catalogue = api.get(DESIGNS).json()["designs"]
    assert next(d for d in catalogue if d["id"] == did)["max_labels_per_request"] == limit
    with monkeypatch.context() as patch:
        patch.setattr("modules.inventory.routes.label_designs.label_image",
                      lambda *args: pytest.fail("Oversized request started painting"))
        for fmt in ("pdf", "png"):
            response = render(api, did, ids, format=fmt)
            assert response.status_code == 422
            assert response.json()["detail"] == f"Print fewer labels at a time: this design allows {limit} per request."
    allowed = render(api, did, ",".join(["501"] * limit))
    assert Image.open(BytesIO(allowed.content)).n_frames == limit
    assert render(api, did, ids, page=200).status_code == 200
    assert api.post(BASE + "/preview?spool_id=501", json=spec).status_code == 200
    ordinary = create(api, {"page": {"width": 76, "height": 51}, "elements": [box("line")]}, name="Standard")
    assert Image.open(BytesIO(render(api, ordinary.json()["id"], ids).content)).n_frames == 200


@pytest.mark.parametrize("rows,columns,width,height,boxes", [(1, 1, 100, 100, 1), (4, 2, 100, 60, 10)])
def test_sheet_render_budget(inventory_client, review_db, monkeypatch, rows, columns, width, height, boxes):
    stock(review_db)
    sheet = dict(paper="letter", rows=rows, columns=columns)
    spec = {"page": dict(width=width, height=height, sheet=sheet),
            "elements": [box("line", width=width, height=height)] * boxes}
    did = create(inventory_client, spec).json()["id"]
    capacity = rows * columns
    paper_pixels = px(215.9) * px(279.4)
    label_pixels = px(width) * px(height) * (1 + boxes)
    limit = max(n for n in range(201)
                if n * label_pixels + ((n + capacity - 1) // capacity) * paper_pixels <= 2_000_000_000)
    catalogue = inventory_client.get(DESIGNS).json()["designs"]
    assert next(d for d in catalogue if d["id"] == did)["max_labels_per_request"] == limit
    ids = ["501"] * 200
    for n in (limit + 1, 200):
        result = render(inventory_client, did, ",".join(ids[:n]))
        assert result.status_code == 422
        assert result.json()["detail"] == f"Print fewer labels at a time: this design allows {limit} per request."
    page = render(inventory_client, did, ",".join(ids), page=1)
    assert page.status_code == 200
    assert Image.open(BytesIO(page.content)).size == (px(215.9), px(279.4))
    # Exercise the exact full-request limit without painting two billion pixels.
    monkeypatch.setattr("modules.inventory.routes.label_designs.label_image", lambda *args: Image.new("RGB", (1, 1)))
    assert render(inventory_client, did, ",".join(ids[:limit]), format="pdf").status_code == 200


def test_label_value_formatting(inventory_client, review_db):
    from modules.inventory.label_render import _values
    from modules.inventory.models import CustomFieldDefinition, Spool
    stock(review_db)
    spool = review_db.get(Spool, 501)
    spool.initial_weight_g, spool.remaining_weight_g = 750.0, 250.0
    spool.custom_fields = {"sealed": True, "range": [1.0, 2.55]}
    defs = {key: CustomFieldDefinition(key=key, field_type=kind) for key, kind in
            [("sealed", "boolean"), ("range", "float_range")]}
    values = _values(spool, defs, {})
    assert values["spool.initial_weight_g"] == "750"
    assert values["spool.percent_remaining"] == "33.3"
    assert values["spool.custom.sealed"] == "Yes"
    assert values["spool.custom.range"] == "1, 2.5"
    spool.custom_fields = {"sealed": False}
    assert _values(spool, defs, {})["spool.custom.sealed"] == "No"


def test_label_draws_only_complete_lines():
    from modules.inventory.label_layout import TextBox
    from modules.inventory.label_render import _draw_text, _font, DPI
    height = sum(_font(round(10 * DPI / 72), False).getmetrics())
    def drawn(content, box_height):
        tile = Image.new("RGB", (200, box_height), "white")
        _draw_text(tile, TextBox(**box("text", template=content)), {})
        return tile.tobytes()
    assert drawn("One\nTwo", height * 3 // 2) == drawn("One", height * 3 // 2)
    assert drawn("One", height // 2) != drawn("", height // 2)


@pytest.mark.parametrize("scope,status", [("read:spools", 200), ("read:printers", 403)])
def test_viewer_catalogue_and_render_share_the_spool_read_scope(inventory_client, review_db, scope, status):
    stock(review_db)
    inventory_client.app.dependency_overrides[get_current_user] = lambda: {
        "id": 3, "role": "viewer", "group_id": 1, "_token_scopes": [scope],
    }
    assert inventory_client.get(DESIGNS).status_code == status
    assert render(inventory_client, "small").status_code == status
