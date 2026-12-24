"""Plate planner through the real library, token and slicer upload routes."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree
import zipfile

import pytest
from sqlalchemy import text

from modules.models_library import mesh_isolation, plate_cache
from tests.test_contracts.test_api_token_delegation_behavior import token_client
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_education_submission_upload import _sliced_3mf
from tests.test_contracts.test_model_preview_authorization_behavior import principal_headers
from tests.test_contracts.test_plate_footprints import part
from tests.test_contracts.test_slicer_receiver import receiver, mint, upload

ROOT = "/api/plate-plans"
SCOPES = ["read:jobs", "write:jobs", "write:models"]


def ok(response):
    assert response.status_code == 200, response.text[:300]
    return response.json()


def store(client, headers, name, content):
    return ok(client.post("/api/print-files/upload", headers=headers, files={"file": (name, content)}))["id"]


@pytest.fixture
def env(receiver, token_client, review_db, tier_license):
    tier_license("pro")
    issue = token_client[1]
    headers = issue(SCOPES)
    fid = store(receiver, headers, "Gear.3mf", part())
    body = dict(name="Run 1", printer_id=9, items=[dict(print_file_id=fid, object="1", count=3)])
    return SimpleNamespace(db=review_db, client=receiver, issue=issue, headers=headers, body=body, fid=fid,
                           dimensions=f"/api/print-files/{fid}/footprints")


def create(e):
    return ok(e.client.post(ROOT, headers=e.headers, json=e.body))


def test_create_cache_update_limits_delete(env, monkeypatch):
    e = env
    boxes = ok(e.client.get(e.dimensions, headers=e.headers))
    assert boxes["reason"] is None and boxes["footprints"][0]["object"] == "1"
    digest = e.db.execute(text("SELECT file_hash FROM print_files WHERE id=:id"), {"id": e.fid}).scalar_one()
    cache = plate_cache.entry_dir(digest) / "footprints.json"
    assert json.loads(cache.read_text()) == dict(version=3, file_hash=digest, footprints=boxes["footprints"])
    with monkeypatch.context() as patch:
        patch.setattr(mesh_isolation, "analyze_blocking", lambda *a, **k: pytest.fail("missed cache"))
        plan = create(e)
    assert len(plan["id"]) == 32 and plan["org_id"] == 1 and plan["created_by_user_id"] == 3
    assert len(plan["layout"][0]["placements"]) == 3
    assert plan["items"][0]["payload_sha256"] == digest
    path = ROOT + "/" + plan["id"]
    assert ok(e.client.get(ROOT, headers=e.headers)) == [plan]
    assert ok(e.client.get(path, headers=e.headers)) == plan
    e.body.update(margin_mm=1, spacing_mm=3, name="Run 2")
    e.body["items"][0]["count"] = 2
    revised = ok(e.client.put(path, headers=e.headers, json=dict(e.body, expected_updated_at=plan["updated_at"])))
    placed = revised["layout"][0]["placements"]
    assert revised["name"] == "Run 2" and len(placed) == 2
    assert placed[0]["x"] == 1 and placed[1]["x"] == 1 + placed[0]["w"] + 3
    e.body["items"][0]["count"] = 501
    assert "500" in e.client.post(ROOT, headers=e.headers, json=e.body).text
    e.body["items"][0]["count"] = 51
    for size, reason in [(None, "Set this printer's bed size first"), (10, "Gear & axle"), (14, "50 plates")]:
        e.db.execute(text("UPDATE printers SET bed_x_mm=:x,bed_y_mm=6 WHERE id=9"), dict(x=size))
        e.db.commit()
        r = e.client.put(path, headers=e.headers, json=dict(e.body, expected_updated_at=revised["updated_at"]))
        assert r.status_code == 422 and reason in r.text
    assert ok(e.client.get(path, headers=e.headers)) == revised
    assert e.client.delete(path, headers=e.headers).status_code == 204
    assert e.client.get(path, headers=e.headers).status_code == 404


def test_rotated_project_round_trip_json_and_hash(env, tmp_path, monkeypatch):
    from modules.models_library import plate_project
    e = env
    e.db.execute(text("UPDATE printers SET bed_x_mm=16,bed_y_mm=76 WHERE id=9"))
    e.db.commit()
    plan = create(e)
    path = ROOT + "/" + plan["id"]
    plate = plan["layout"][0]
    expected = plate["placements"]
    assert len(expected) == 3 and all(p["rotated"] for p in expected)
    assert ok(e.client.get(path + "/plan.json", headers=e.headers)) == dict(
        printer_model="Bambu Lab P1S", bed=dict(x_mm=16, y_mm=76), filaments=[],
        items=[dict(name="Gear & axle", role="item", count=3, footprints=[
            {k: p[k] for k in ("x", "y", "w", "d")} for p in expected])])
    url = path + "/plates/1/project.3mf"
    # Three placements share the one four-vertex, four-triangle mesh.
    monkeypatch.setattr(plate_project, "_MAX_EMITTED_VERTICES", 4)
    monkeypatch.setattr(plate_project, "_MAX_EMITTED_TRIANGLES", 4)
    r = e.client.get(url, headers=e.headers)
    assert r.status_code == 200
    assert f'odin-plan-{plan["id"][:8]}-r1-plate-1.3mf' in r.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as archive:
        assert set(archive.namelist()) == {"[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"}
        model = ElementTree.fromstring(archive.read("3D/3dmodel.model"))
        assert len(model.findall(".//{*}mesh")) == 1
        assert min(float(v.get("z")) for v in model.findall(".//{*}vertex")) == 0
    saved = tmp_path / "arranged.3mf"
    saved.write_bytes(r.content)
    boxes = mesh_isolation.analyze_blocking(saved, mode="footprints").footprints
    assert len(boxes) == len(expected)
    for box, p in zip(boxes, expected):
        assert [box[k] for k in "xywd"] == pytest.approx([p[k] for k in "xywd"], abs=.01)
        assert box["h"] == 5 and box["name"] == "Gear & axle"
    assert e.db.execute(text("SELECT count(*) FROM audit_logs WHERE action='plate_plan.downloaded'")).scalar() == 2
    stored = e.db.execute(text("SELECT stored_path FROM print_files WHERE id=:id"), dict(id=e.fid)).scalar_one()
    Path(stored).write_bytes(part("inch"))
    refused = e.client.get(url, headers=e.headers)
    assert refused.status_code == 409
    assert refused.json()["detail"] == "This file changed since the plan was made. Rebuild the plan."
    assert ok(e.client.get(path, headers=e.headers)) == plan


def test_tiers_scopes_and_ownership(env, tier_license):
    e = env
    path = ROOT + "/" + create(e)["id"]
    for tier in ("pro", "education", "enterprise"):
        tier_license(tier)
        assert e.client.get(path, headers=e.headers).status_code == 200
    tier_license(None)
    assert e.client.get(path, headers=e.headers).status_code == 403
    tier_license("education")
    assert e.client.get(path, headers=e.issue(["read:models"])).status_code == 403
    assert e.client.post(ROOT, headers=e.issue(["read:jobs"]), json=e.body).status_code == 403
    foreign = principal_headers(e.issue, e.db, 5, SCOPES)
    viewer = principal_headers(e.issue, e.db, 2, SCOPES)
    assert e.client.get(path, headers=viewer).status_code == 403
    assert e.client.get(path, headers=foreign).status_code == 404
    assert ok(e.client.get(ROOT, headers=foreign)) == []
    assert e.client.get(e.dimensions, headers=foreign).status_code == 404
    assert e.client.delete(path, headers=foreign).status_code == 404
    e.db.execute(text("UPDATE users SET role='operator' WHERE id=1"))
    e.db.commit()
    student = principal_headers(e.issue, e.db, 1, SCOPES)
    assert e.client.get(ROOT, headers=student).status_code == 403
    assert e.client.get("/api/print-files/11/footprints", headers=e.headers).status_code == 404
    e.db.execute(text("UPDATE print_files SET org_id=2 WHERE id=:id"), dict(id=e.fid))
    e.db.commit()
    assert e.client.get(path, headers=e.headers).status_code == 404
    assert ok(e.client.get(ROOT, headers=e.headers)) == []
    assert e.client.post(ROOT, headers=e.headers, json=e.body).status_code == 404


def test_link_unlink_and_automatic_upload(env):
    e = env
    plan = create(e)
    prefix = f'odin-plan-{plan["id"][:8]}-r1-plate-1'
    path = ROOT + "/" + plan["id"]
    link = path + "/plates/1/sliced"

    def linked():
        return ok(e.client.get(path, headers=e.headers))["layout"][0]["sliced_print_file_id"]

    assert e.client.post(link, headers=e.headers, json=dict(print_file_id=e.fid)).status_code == 422
    foreign = principal_headers(e.issue, e.db, 5, SCOPES)
    other = store(e.client, foreign, prefix + ".3mf", _sliced_3mf())
    assert e.client.post(link, headers=e.headers, json=dict(print_file_id=other)).status_code == 404
    store(e.client, e.headers, prefix + "0.3mf", _sliced_3mf())
    store(e.client, e.headers, prefix + ".3mf", part())
    assert linked() is None
    sliced = store(e.client, e.headers, prefix + "-sliced.gcode.3mf", _sliced_3mf())
    assert linked() == sliced
    assert ok(e.client.get(f"/api/print-files/{sliced}/footprints", headers=e.headers)) == {
        "footprints": [], "reason": "This file has no model geometry. Upload the 3MF project file to plan with it."}
    second = store(e.client, e.headers, prefix + ".3mf", _sliced_3mf())
    assert linked() == sliced
    ok(e.client.delete(link, headers=e.headers))
    assert linked() is None
    tied = ok(e.client.post(link, headers=e.headers, json=dict(print_file_id=second)))
    assert linked() == second
    revised = ok(e.client.put(path, headers=e.headers, json=dict(e.body, expected_updated_at=tied["updated_at"])))
    assert plan["revision"] == tied["revision"] == 1 and revised["revision"] == 2
    assert linked() is None
    r = upload(e.client, mint(e.client), prefix + ".3mf", _sliced_3mf())
    assert r.status_code < 300, r.text
    assert linked() is None
    prefix = prefix.replace("-r1-", "-r2-")
    assert prefix in e.client.get(path + "/plates/1/project.3mf", headers=e.headers).headers["content-disposition"]
    r = upload(e.client, mint(e.client), prefix + ".3mf", _sliced_3mf())
    assert r.status_code < 300, r.text
    assert linked() not in (None, sliced, second)


def test_multiple_sources_and_controlled_file_recheck(env, tmp_path):
    from tests.test_contracts.test_plate_cache_routes import mark_controlled
    e = env
    other = store(e.client, e.headers, "Second.3mf", part("centimeter", 2))
    e.body["items"] += [dict(print_file_id=other, object="2", count=1),
                        dict(print_file_id=e.fid, object="1", count=1)]
    plan = create(e)
    assert [i["count"] for i in plan["items"]] == [4, 1]
    path = ROOT + "/" + plan["id"]
    url = path + "/plates/1/project.3mf"
    response = e.client.get(url, headers=e.headers)
    assert response.status_code == 200
    destination = tmp_path / "multiple.3mf"
    destination.write_bytes(response.content)
    actual = mesh_isolation.analyze_blocking(destination, mode="footprints").footprints
    assert len(actual) == 5
    for box, p in zip(actual, plan["layout"][0]["placements"]):
        assert [box[k] for k in "xywd"] == pytest.approx([p[k] for k in "xywd"], abs=.01)
    mark_controlled(e, other)
    assert ok(e.client.get(ROOT, headers=e.headers)) == []
    for uri in (path, path + "/plan.json", url):
        assert e.client.get(uri, headers=e.headers).status_code == 404


def test_gcode_return_and_stale_automatic_link(env):
    from modules.models_library.plate_plans import link
    e = env
    e.db.execute(text("UPDATE printers SET api_type='moonraker' WHERE id=9"))
    e.db.commit()
    stale = create(e)
    path = ROOT + "/" + stale["id"]
    prefix = f'odin-plan-{stale["id"][:8]}-r1-plate-1'
    first = store(e.client, e.issue(["write:models"]), prefix + ".gcode", b"G28\n")
    assert ok(e.client.get(path, headers=e.headers))["layout"][0]["sliced_print_file_id"] is None
    second = store(e.client, e.headers, prefix + "_new.gcode", b"G28\nM84\n")
    assert ok(e.client.get(path, headers=e.headers))["layout"][0]["sliced_print_file_id"] == second
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as conflict:
        link(e.db, dict(id=3, role="admin", group_id=1), stale, 1, first, automatic=True)
    assert conflict.value.status_code == 409
    e.db.rollback()
    assert ok(e.client.get(path, headers=e.headers))["layout"][0]["sliced_print_file_id"] == second


def test_wrong_scope_refused_on_every_alias(env):
    from core.rbac_routes import ACTION_ROUTES
    read_only = env.issue(["read:jobs"])
    write_only = env.issue(["write:jobs"])
    for method, template in ACTION_ROUTES["plate_plans.manage"]:
        path = template.format(file_id=env.fid, plan_id="0" * 32, n=1)
        headers = write_only if method == "GET" else read_only
        for uri in (path, "/api/v1" + path[4:]):
            r = env.client.request(method, uri, headers=headers)
            assert r.status_code == 403, (method, uri, r.status_code)


def remove_file(e, fid, how):
    if how == "row":
        assert ok(e.client.delete(f"/api/print-files/{fid}", headers=e.headers))["deleted"]
    elif how == "disk":
        Path(e.db.execute(text("SELECT stored_path FROM print_files WHERE id=:id"), dict(id=fid)).scalar_one()).unlink()
    elif how == "hash":
        e.db.execute(text("UPDATE print_files SET file_hash=:h WHERE id=:id"), dict(id=fid, h="a"*64))
    else:
        e.db.execute(text("UPDATE print_files SET blob_state='missing' WHERE id=:id"), dict(id=fid))
    e.db.commit()


@pytest.mark.parametrize("how", ["row", "disk", "state"])
def test_missing_source_allows_rebuild_and_deletion(env, how):
    e = env
    plan = create(e)
    path = ROOT + "/" + plan["id"]
    remove_file(e, e.fid, how)
    current = ok(e.client.get(path, headers=e.headers))
    assert current["items"][0]["available"] is False
    assert ok(e.client.get(ROOT, headers=e.headers)) == [current]
    response = e.client.get(path + "/plates/1/project.3mf", headers=e.headers)
    assert response.status_code == 409
    assert response.json()["detail"] == "A file used by this plan was deleted. Rebuild the plan."
    other = store(e.client, e.headers, "Replacement.3mf", part())
    e.body["items"][0]["print_file_id"] = other
    revised = ok(e.client.put(path, headers=e.headers, json=dict(e.body, expected_updated_at=plan["updated_at"])))
    assert revised["items"][0]["available"] is True
    assert e.client.get(path + "/plates/1/project.3mf", headers=e.headers).status_code == 200
    remove_file(e, other, how)
    assert e.client.delete(path, headers=e.headers).status_code == 204


@pytest.mark.parametrize("how", ["row", "disk", "state", "hash"])
def test_missing_slice_cleared_only_on_next_write(env, how):
    e = env
    e.body["spacing_mm"] = 250
    path = ROOT + "/" + create(e)["id"]
    link = path + "/plates/1/sliced"
    sliced = store(e.client, e.headers, "Plate.3mf", _sliced_3mf())
    tied = ok(e.client.post(link, headers=e.headers, json=dict(print_file_id=sliced)))
    digest = e.db.execute(text("SELECT file_hash FROM print_files WHERE id=:id"), dict(id=sliced)).scalar_one()
    assert tied["layout"][0]["sliced_sha256"] == digest
    remove_file(e, sliced, how)
    current = ok(e.client.get(path, headers=e.headers))
    assert current["layout"][0]["sliced_print_file_id"] is current["layout"][0]["sliced_sha256"] is None
    assert current["updated_at"] == tied["updated_at"] and ok(e.client.get(ROOT, headers=e.headers)) == [current]
    stored = text("SELECT layout_json FROM plate_plans")
    assert json.loads(e.db.execute(stored).scalar_one()) == tied["layout"]
    other = store(e.client, e.headers, "New.3mf", _sliced_3mf())
    ok(e.client.post(path + "/plates/2/sliced", headers=e.headers, json=dict(print_file_id=other)))
    assert json.loads(e.db.execute(stored).scalar_one())[0] == current["layout"][0]
    replaced = ok(e.client.post(link, headers=e.headers, json=dict(print_file_id=other)))
    assert replaced["layout"][0]["sliced_print_file_id"] == other


def test_inaccessible_slice_hides_plan_even_if_blob_missing(env):
    from tests.test_contracts.test_plate_cache_routes import mark_controlled
    e = env
    path = ROOT + "/" + create(e)["id"]
    link = path + "/plates/1/sliced"
    sliced = store(e.client, e.headers, "Plate.3mf", _sliced_3mf())
    ok(e.client.post(link, headers=e.headers, json=dict(print_file_id=sliced)))
    mark_controlled(e, sliced)
    remove_file(e, sliced, "disk")
    assert ok(e.client.get(ROOT, headers=e.headers)) == []
    assert e.client.get(path, headers=e.headers).status_code == 404
    assert e.client.delete(link, headers=e.headers).status_code == 404
    assert e.client.delete(path, headers=e.headers).status_code == 404


def test_plan_owner_with_shared_printer(env):
    e = env
    e.headers = principal_headers(e.issue, e.db, 4, SCOPES)
    e.db.execute(text("UPDATE print_files SET org_id=NULL,model_id=NULL WHERE id=:id"), dict(id=e.fid))
    e.db.execute(text("UPDATE users SET role='admin',group_id=NULL WHERE id=4"))
    e.db.commit()
    assert e.client.post(ROOT, headers=e.headers, json=e.body).status_code == 404
    assert e.db.execute(text("SELECT count(*) FROM plate_plans")).scalar_one() == 0
    e.db.execute(text("UPDATE printers SET shared=TRUE WHERE id=9"))
    e.db.execute(text("UPDATE users SET role='operator' WHERE id=4"))
    e.db.commit()
    global_plan = create(e)
    assert global_plan["org_id"] is None
    path = ROOT + "/" + global_plan["id"]
    e.db.execute(text("UPDATE users SET group_id=2 WHERE id=4"))
    e.db.commit()
    assert ok(e.client.get(path, headers=e.headers)) == global_plan
    assert create(e)["org_id"] == 2
    e.db.execute(text("UPDATE users SET role='admin',group_id=NULL WHERE id=4"))
    e.db.execute(text("UPDATE print_files SET org_id=2 WHERE id=:id"), dict(id=e.fid))
    e.db.commit()
    assert e.client.post(ROOT, headers=e.headers, json=e.body).status_code == 404
    assert e.db.execute(text("SELECT count(*) FROM plate_plans")).scalar_one() == 2
    assert e.client.get(path, headers=e.headers).status_code == 404
    assert [p["org_id"] for p in ok(e.client.get(ROOT, headers=e.headers))] == [2]


def test_superadmin_update_uses_plan_organization(env):
    e = env
    owner = principal_headers(e.issue, e.db, 5, SCOPES)
    admin = principal_headers(e.issue, e.db, 4, SCOPES)
    other = store(e.client, e.headers, "Other.3mf", part("centimeter"))
    e.db.execute(text("INSERT INTO groups (id,name,is_org) VALUES (3,'third',TRUE)"))
    e.db.execute(text("UPDATE users SET role='admin',group_id=NULL WHERE id=4"))
    e.db.execute(text("INSERT INTO printers (id,name,org_id,shared,bed_x_mm,bed_y_mm) VALUES "
                      "(20,'Owner',2,FALSE,256,256),(30,'Other',3,FALSE,256,256)"))
    e.db.execute(text("UPDATE print_files SET org_id=2,model_id=NULL WHERE id=:id"), dict(id=e.fid))
    e.db.execute(text("UPDATE print_files SET org_id=3,model_id=NULL WHERE id=:id"), dict(id=other))
    e.db.commit()
    e.body["printer_id"] = 20
    plan = ok(e.client.post(ROOT, headers=owner, json=e.body))
    path = ROOT + "/" + plan["id"]
    update = dict(e.body, name="Revised", expected_updated_at=plan["updated_at"])
    stored = text("SELECT * FROM plate_plans")
    before = e.db.execute(stored).one()
    for change in (dict(printer_id=30), dict(items=[dict(e.body["items"][0], print_file_id=other)])):
        assert e.client.put(path, headers=admin, json=dict(update, **change)).status_code == 404
        assert e.db.execute(stored).one() == before
    e.db.execute(text("UPDATE printers SET shared=TRUE WHERE id=30"))
    e.db.commit()
    revised = ok(e.client.put(path, headers=admin, json=dict(update, printer_id=30)))
    assert revised["org_id"] == 2 and revised["revision"] == 2
    assert ok(e.client.get(path, headers=owner)) == revised
    e.db.execute(text("UPDATE printers SET shared=FALSE WHERE id=30"))
    e.db.commit()
    unavailable = dict(revised, printer_id=None, printer_available=False)
    for headers in (owner, admin):
        assert ok(e.client.get(path, headers=headers)) == unavailable
        assert ok(e.client.get(ROOT, headers=headers)) == [unavailable]


def test_file_under_another_organizations_model_is_refused(env):
    e = env
    owner = principal_headers(e.issue, e.db, 5, SCOPES)
    admin = principal_headers(e.issue, e.db, 4, SCOPES)
    other = store(e.client, e.headers, "Other.3mf", part("centimeter"))
    e.db.execute(text("INSERT INTO groups (id,name,is_org) VALUES (3,'third',TRUE)"))
    e.db.execute(text("UPDATE users SET role='admin',group_id=NULL WHERE id=4"))
    e.db.execute(text("INSERT INTO printers (id,name,org_id,shared,bed_x_mm,bed_y_mm) VALUES (20,'Owner',2,FALSE,256,256)"))
    e.db.execute(text("UPDATE print_files SET org_id=2,model_id=NULL WHERE id=:id"), dict(id=e.fid))
    model = e.db.execute(text("SELECT model_id FROM print_files WHERE id=:id"), dict(id=other)).scalar()
    assert model is not None
    # The file itself has no organization, but its model belongs to a third one.
    e.db.execute(text("UPDATE models SET org_id=3 WHERE id=:id"), dict(id=model))
    e.db.execute(text("UPDATE print_files SET org_id=NULL WHERE id=:id"), dict(id=other))
    e.db.commit()
    e.body["printer_id"] = 20
    plan = ok(e.client.post(ROOT, headers=owner, json=e.body))
    path = ROOT + "/" + plan["id"]
    stored = text("SELECT * FROM plate_plans")
    before = e.db.execute(stored).one()
    change = dict(e.body, expected_updated_at=plan["updated_at"],
                  items=[dict(e.body["items"][0], print_file_id=other)])
    assert e.client.put(path, headers=admin, json=change).status_code == 404
    assert e.db.execute(stored).one() == before
    assert ok(e.client.get(path, headers=owner)) == plan


@pytest.mark.parametrize("loss", ["unshared", "deleted"])
def test_plan_outlives_shared_printer(env, loss):
    e = env
    e.headers = principal_headers(e.issue, e.db, 5, SCOPES)
    e.db.execute(text("INSERT INTO groups (id,name,is_org) VALUES (3,'third',TRUE)"))
    e.db.execute(text("INSERT INTO printers (id,name,model,org_id,shared,bed_x_mm,bed_y_mm,api_type,is_active) VALUES "
                      "(20,'Owner','Local',2,FALSE,250,250,'bambu',TRUE),"
                      "(30,'Shared printer','P1S',3,TRUE,256,256,'bambu',TRUE)"))
    e.db.execute(text("UPDATE print_files SET org_id=2,model_id=NULL WHERE id=:id"), dict(id=e.fid))
    e.db.commit()
    e.body["printer_id"] = 30
    plan = create(e)
    assert plan["org_id"] == 2 and plan["printer_available"] is True
    path = ROOT + "/" + plan["id"]
    link = path + "/plates/1/sliced"
    disposable = ROOT + "/" + create(e)["id"]
    sliced = store(e.client, e.headers, "Plate.3mf", _sliced_3mf())
    tied = ok(e.client.post(link, headers=e.headers, json=dict(print_file_id=sliced)))
    if loss == "deleted":
        e.db.execute(text("DELETE FROM printers WHERE id=30"))
    else:
        e.db.execute(text("UPDATE printers SET shared=FALSE,name='Private',model='Changed',bed_x_mm=100 WHERE id=30"))
    e.db.commit()

    assert e.client.delete(disposable, headers=e.headers).status_code == 204
    stored = text("SELECT * FROM plate_plans")
    before = e.db.execute(stored).one()
    assert before.printer_id == (None if loss == "deleted" else 30)
    current = ok(e.client.get(path, headers=e.headers))
    assert current == dict(tied, printer_id=None, printer_available=False)
    assert current["printer_model"] == "P1S" and "printer_name" not in current
    assert ok(e.client.get(ROOT, headers=e.headers)) == [current]
    assert e.db.execute(stored).one() == before
    assert ok(e.client.get(path + "/plan.json", headers=e.headers))["bed"] == dict(x_mm=256, y_mm=256)
    assert e.client.get(path + "/plates/1/project.3mf", headers=e.headers).status_code == 200

    untied = ok(e.client.delete(link, headers=e.headers))
    assert untied["layout"][0]["sliced_print_file_id"] is None
    prefix = f'odin-plan-{plan["id"][:8]}-r1-plate-1'
    returned = store(e.client, e.headers, prefix + ".3mf", _sliced_3mf())
    refused = e.client.post(link, headers=e.headers, json=dict(print_file_id=returned))
    assert refused.status_code == 409
    assert refused.json()["detail"] == "This plan's printer is no longer available. Rebuild the plan for another printer."
    assert ok(e.client.get(path, headers=e.headers)) == untied
    update = dict(e.body, expected_updated_at=untied["updated_at"])
    assert e.client.put(path, headers=e.headers, json=update).status_code == 404
    rebuilt = ok(e.client.put(path, headers=e.headers, json=dict(update, printer_id=20)))
    assert rebuilt["printer_available"] is True and rebuilt["printer_id"] == 20


def test_unscoped_slice_is_visible_until_owned_by_another_organization(env):
    e = env
    path = ROOT + "/" + create(e)["id"]
    sliced = store(e.client, e.headers, "Plate.3mf", _sliced_3mf())
    e.db.execute(text("UPDATE print_files SET org_id=NULL,model_id=NULL WHERE id=:id"), dict(id=sliced))
    e.db.commit()
    tied = ok(e.client.post(path + "/plates/1/sliced", headers=e.headers, json=dict(print_file_id=sliced)))
    assert tied["layout"][0]["sliced_print_file_id"] == sliced
    assert ok(e.client.get(path, headers=e.headers)) == tied
    e.db.execute(text("UPDATE print_files SET org_id=2 WHERE id=:id"), dict(id=sliced))
    e.db.execute(text("UPDATE users SET role='admin',group_id=NULL WHERE id=4"))
    e.db.commit()
    admin = principal_headers(e.issue, e.db, 4, SCOPES)
    assert e.client.get(path, headers=admin).status_code == 404


def test_refused_read_before_commit_leaves_no_plan(env):
    e = env
    e.db.execute(text("""CREATE TRIGGER change_owner AFTER INSERT ON plate_plans
                       BEGIN UPDATE plate_plans SET org_id=2 WHERE id=NEW.id; END"""))
    e.db.commit()
    assert e.client.post(ROOT, headers=e.headers, json=e.body).status_code == 404
    assert e.db.execute(text("SELECT count(*) FROM plate_plans")).scalar_one() == 0
    assert e.db.execute(text("SELECT count(*) FROM audit_logs WHERE action='plate_plan.created'")).scalar_one() == 0


def test_two_editors_and_queued_slice(env):
    e = env
    plan = create(e)
    path = ROOT + "/" + plan["id"]
    link = path + "/plates/1/sliced"
    e.db.execute(text("UPDATE users SET role='operator' WHERE id=4"))
    e.db.commit()
    second = principal_headers(e.issue, e.db, 4, SCOPES)
    stale = ok(e.client.get(path, headers=second))["updated_at"]
    assert e.client.put(path, headers=second, json=e.body).status_code == 422
    sliced = store(e.client, e.headers, "Queued.3mf", _sliced_3mf())
    e.db.execute(text("INSERT INTO jobs(item_name, status, print_file_id) VALUES ('Gear','pending',:id)"), dict(id=sliced))
    e.db.commit()
    tie = dict(print_file_id=sliced, expected_updated_at=stale)
    tied = ok(e.client.post(link, headers=e.headers, json=tie))
    assert tied["layout"][0]["sliced_print_file_id"] == sliced
    for response in (
        e.client.put(path, headers=second, json=dict(e.body, expected_updated_at=stale)),
        e.client.post(link, headers=second, json=tie),
        e.client.delete(link, headers=second, params=dict(expected_updated_at=stale)),
        e.client.request("DELETE", link, headers=second, json=dict(expected_updated_at=stale)),
    ):
        assert response.status_code == 409
        assert response.json()["detail"] == "This plan changed. Refresh it and try again."
    assert ok(e.client.get(path, headers=second)) == tied
    untied = ok(e.client.delete(link, headers=second, params=dict(expected_updated_at=tied["updated_at"])))
    assert untied["layout"][0]["sliced_print_file_id"] is None and untied["revision"] == 1


def test_slice_refusals(env):
    e = env
    link = ROOT + "/" + create(e)["id"] + "/plates/1/sliced"

    def reason(fid):
        response = e.client.post(link, headers=e.headers, json=dict(print_file_id=fid))
        assert response.status_code == 422
        return response.json()["detail"]

    assert reason(e.fid) == "This file has not been sliced."
    other = store(e.client, e.headers, "Other.gcode", b"G28\n")
    assert reason(other) == "This file is not for this printer."
    remove_file(e, other, "disk")
    assert reason(other) == "This file is missing. Upload it again."
