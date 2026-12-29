"""Spoolman custom field import contracts, using only in-process upstream data."""
import json

import pytest

from core.models import AuditLog
from modules.inventory.models import CustomFieldDefinition, FilamentLibrary, Spool
from modules.inventory.routes import drying_logs
from modules.inventory.spoolman_projection import project_filament, project_spool
from tests.test_contracts.test_spoolman_import import _make_spool, import_api, review_db  # noqa: F401


def field(key, field_type="text", *, entity="spool", org_id=None, **options):
    return CustomFieldDefinition(entity=entity, org_id=org_id, key=key, label=key.title(),
                                 field_type=field_type, **options)


def spool(sid, spool_extra, filament_extra=None, **options):
    raw = _make_spool(sid, **options)
    raw["extra"] = {k: json.dumps(v) for k, v in spool_extra.items()}
    raw["filament"]["extra"] = {k: json.dumps(v) for k, v in (filament_extra or {}).items()}
    return raw


@pytest.mark.parametrize("project", [project_spool, project_filament])
def test_project_extra_shapes_and_bounds(project):
    accepted = {"k" * 64: "v" * 1998, "whole": 0, "decimal": -2.5, "flag": False,
                "mixed": [1, "two", 3.5], "limit": list(range(50)), "empty_list": []}
    rejected = {
        "number": 12, "bad_json": "abc", "object": '{"nested":1}', "sublist": "[[1]]",
        "bool_list": "[true]", "null_list": "[null]", "infinity": "1e999", "nan": "[NaN]",
        "k" * 65: "0", "long": json.dumps("x" * 1999), "control\x85": "0",
        "too_many": json.dumps(list(range(51))), "": "0", 7: "0",
        "surrogate": r'"\ud800"', "nested": "[" * 999 + "]" * 999,
    }
    extra = {k: json.dumps(v) for k, v in accepted.items()}
    extra.update(rejected)
    extra.update(raw_null=None, raw_empty="", null="null", empty='""')
    projected = project({"id": 1, "extra": extra, "ignored_upstream": "unknown"})
    assert projected["data"]["extra"] == accepted
    assert projected["ignored_values"] == len(rejected)
    assert "ignored_upstream" not in projected["data"]
    for invalid in ([], 1, None, ""):
        result = project({"extra": invalid})
        assert result["data"]["extra"] == {} and result["ignored_values"] == 1
    extra = {f"field{i}": "1" for i in range(31)}
    result = project({"extra": extra})
    assert list(result["data"]["extra"]) == list(extra)[:30]
    assert result["ignored_values"] == 1


@pytest.mark.parametrize("before,valid,after", [(25, 10, 0), (0, 35, 0), (0, 30, 8)])
def test_only_nonempty_extras_use_the_limit(before, valid, after):
    empty = [None, "", " null ", ' "" ']
    extra = {f"before{i}": empty[i % len(empty)] for i in range(before)}
    values = {f"field{i}": "1" for i in range(valid)}
    extra.update(values)
    extra.update({f"after{i}": empty[i % len(empty)] for i in range(after)})
    result = project_spool({"extra": extra})
    assert list(result["data"]["extra"]) == list(values)[:30]
    assert result["ignored_values"] == max(0, valid - 30)


def test_preview_drops_unsafe_extra_integers(import_api):
    client, db, rows = import_api
    limit = 2**53 - 1
    db.add(field("bounds", "integer_range"))
    db.commit()
    rows.append(spool(1, {"bounds": [-limit, limit], "positive": limit + 1,
                          "negative": [0, -limit - 1], "huge": 10**399,
                          "huge_list": [10**399]}))
    response = client.post("/api/spoolman/import/preview")
    assert response.status_code == 200
    preview = response.json()
    assert preview["ignored_values"] == 4
    assert [e["spoolman_key"] for e in preview["custom_fields"]["spool"]] == ["bounds"]
    assert preview["new"][0]["custom_fields"] == {"bounds": [-limit, limit]}


def test_project_nested_filament_skips_vendor_extras():
    source = {"extra": {"Grade": '"A"'}, "unknown": 99, "vendor": {"extra": 100, "unknown": 1}}
    result = project_spool({"filament": source})
    assert result["data"]["filament"]["extra"] == {"Grade": "A"}
    assert "unknown" not in result["data"]["filament"]
    assert result["data"]["filament"]["vendor"] == {"name": None, "empty_spool_weight": None}
    assert result["ignored_values"] == 0


def test_mapping_type_scope_collision_and_filament_counts(import_api):
    client, db, rows = import_api
    choices = {"choices": ["A", "B"]}
    db.add_all([field("batch_id", org_id=1), field("count", "integer"), field("qty", "integer_range"),
                field("ratio", "float"), field("span", "float_range"), field("ready", "boolean"),
                field("when", "datetime"), field("grade", "choice", **choices),
                field("tags", "choice", multi_choice=True, **choices), field("other", org_id=2),
                field("finish", entity="filament")])
    db.commit()
    good = {"batch/id": "loses", "!Batch .. ID!": "  retained  ", "count": 3, "qty": [1, 2],
            "ratio": 2, "span": [1, 2.5], "ready": False, "when": "2026-10-01T10:00:00+02:00",
            "grade": "A", "tags": ["A", "B"], "other": "foreign", "2nd": 2}
    bad = {"!Batch .. ID!": 1, "batch/id": "still loses", "count": True, "qty": [2, 1],
           "ratio": "3", "span": [1], "ready": 0, "when": "2026-10-01", "grade": ["A", "B"], "tags": "C"}
    rows.extend([spool(1, good, {"Finish": " Matte "}), spool(2, bad, {"Finish": " Matte "}),
                 spool(3, {"archived_only": 1}, archived=True)])
    preview = client.post("/api/spoolman/import/preview").json()
    expected = {"batch_id": "retained", "count": 3, "qty": [1, 2], "ratio": 2.0, "span": [1.0, 2.5],
                "ready": False, "when": "2026-10-01T08:00:00Z", "grade": "A", "tags": ["A", "B"]}
    assert [r["custom_fields"] for r in preview["new"]] == [expected, {}]
    filament, = preview["filaments_to_create"]
    assert filament["custom_fields"] == {"finish": "Matte"}
    assert preview["totals"]["custom_values"] == len(expected) + 1
    summary = preview["custom_fields"]
    assert summary["truncated"] is False
    entries = {entry["spoolman_key"]: entry for entry in summary["spool"]}
    assert list(entries) == sorted(good)
    for name, entry in entries.items():
        if name in ("other", "2nd"):
            assert entry == dict(spoolman_key=name, odin_key=None, label=None, status="unmapped",
                                 rows=1, usable=0, not_usable=0)
        else:
            usable = int(name != "batch/id")
            assert (entry["rows"], entry["usable"], entry["not_usable"]) == (2, usable, 2 - usable)
            assert entry["status"] == "mapped"
    assert entries["!Batch .. ID!"]["odin_key"] == "batch_id"
    assert summary["filament"] == [dict(spoolman_key="Finish", odin_key="finish", label="Finish",
                                        rows=1, usable=1, not_usable=0, status="mapped")]


def test_preview_reshapes_choice_and_offsetless_datetime(import_api):
    client, db, rows = import_api
    db.add_all([field("grade", "choice", choices=["A"]), field("tags", "choice", multi_choice=True,
                choices=["B"]), field("when", "datetime")])
    db.commit()
    rows.extend([spool(1, {"grade": ["A"], "tags": "B", "when": "2026-10-01T10:00:00"}),
                 spool(2, {"grade": ["missing"], "tags": "missing", "when": "not a date"})])
    preview = client.post("/api/spoolman/import/preview").json()
    assert [r["custom_fields"] for r in preview["new"]] == [
        {"grade": "A", "tags": ["B"], "when": "2026-10-01T10:00:00Z"}, {}]
    for entry in preview["custom_fields"]["spool"]:
        assert (entry["usable"], entry["not_usable"]) == (1, 1)


def test_per_entity_cap_preserves_totals_and_audit(import_api):
    client, db, rows = import_api
    db.add_all([field("zz"), field("zz", entity="filament")])
    db.commit()
    for i in reversed(range(4)):
        extras = {f"k{i}_{j:02}": j for j in range(29)}
        extras["zz"] = "kept beyond preview cap"
        rows.append(spool(i + 1, extras, extras, fil_id=i + 1))
    preview = client.post("/api/spoolman/import/preview").json()
    assert preview["custom_fields"]["truncated"] is True
    for entity in ("spool", "filament"):
        keys = [entry["spoolman_key"] for entry in preview["custom_fields"][entity]]
        assert keys == [f"k{i}_{j:02}" for i in range(4) for j in range(29)][:100]
    assert preview["totals"]["custom_values"] == 8
    result = client.post("/api/spoolman/import", json={"snapshot": preview["snapshot"]}).json()
    assert result["custom_values"] == 8
    audit = db.query(AuditLog).filter_by(action="spoolman.imported").one()
    assert audit.details["custom_keys_unmapped"] == 232


@pytest.mark.parametrize("change", ["spool", "filament", "add", "delete", "label", "unmapped"])
def test_confirm_refuses_changed_extras_or_matching_definition(import_api, change):
    client, db, rows = import_api
    definition = field("grade")
    db.add_all([definition, field("grade", entity="filament")])
    db.commit()
    rows.append(spool(1, {"Grade": "A", "finish": "Shiny"}, {"Grade": "B"}))
    snapshot = client.post("/api/spoolman/import/preview").json()["snapshot"]
    if change == "spool":
        rows[0]["extra"]["Grade"] = '"B"'
    elif change == "filament":
        rows[0]["filament"]["extra"]["Grade"] = '"C"'
    elif change == "unmapped":
        rows[0]["extra"]["finish"] = '"Matte"'
    elif change == "add":
        db.add(field("finish"))
    elif change == "delete":
        db.delete(definition)
    else:
        definition.label = "Quality"
    db.commit()
    response = client.post("/api/spoolman/import", json={"snapshot": snapshot, "custom_fields": False})
    assert response.status_code == 409
    assert response.json()["detail"] == "Spoolman changed since the preview. Preview again."
    assert db.query(Spool).count() == db.query(FilamentLibrary).count() == 0


@pytest.mark.parametrize("include", [True, False])
def test_confirm_selected_records_readback_audit_and_repeat(import_api, include):
    client, db, rows = import_api
    client.app.include_router(drying_logs.router, prefix="/api")
    existing = FilamentLibrary(brand="Existing", name="Old", material="PLA", spoolman_filament_id=7,
                               custom_fields={"finish": "Original"})
    db.add_all([existing, field("grade"), field("finish", entity="filament")])
    db.flush()
    linked = Spool(filament_id=existing.id, spoolman_spool_id=5, org_id=1, custom_fields={"grade": "Original"})
    db.add(linked)
    db.commit()
    rows.extend([spool(i, {"Grade": " A ", "Unmatched": "private"}, {"Finish": "Matte"}) for i in (1, 2, 3)])
    rows.extend([spool(4, {}, {"OnlyOnExisting": 1, "Finish": "wrong"}, fil_id=7),
                 spool(5, {"OnlyOnLinked": 1, "Grade": "wrong"})])
    preview = client.post("/api/spoolman/import/preview").json()
    assert preview["totals"]["custom_values"] == 4
    assert "OnlyOn" not in json.dumps(preview)
    request = {"snapshot": preview["snapshot"], "spool_ids": [1, 2, 4]}
    if not include:
        request["custom_fields"] = False
    result = client.post("/api/spoolman/import", json=request).json()
    assert result["custom_values"] == (3 if include else 0)
    for sid in result["spool_ids"][:2]:
        assert client.get(f"/api/spools/{sid}").json()["custom_fields"] == ({"grade": "A"} if include else {})
    fid, = result["filament_ids"]
    assert client.get(f"/api/filaments/lib_{fid}").json()["custom_fields"] == ({"finish": "Matte"} if include else {})
    assert client.get(f"/api/filaments/lib_{existing.id}").json()["custom_fields"] == {"finish": "Original"}
    assert client.get(f"/api/spools/{linked.id}").json()["custom_fields"] == {"grade": "Original"}
    assert client.post("/api/spoolman/import", json=request).status_code == 409
    assert db.query(Spool).count() == 4
    audit = db.query(AuditLog).filter_by(action="spoolman.imported").one().details
    assert audit["custom_values"] == result["custom_values"] and audit["custom_keys_unmapped"] == 1
    assert set(audit) == {"_writer", "custom_values", "custom_keys_unmapped", "created_spools", "created_filaments", "linked",
                          "linked_elsewhere", "skipped", "ignored_values", "spool_ids", "filament_ids",
                          "spool_ids_truncated", "filament_ids_truncated"}


def test_custom_fields_and_new_records_roll_back_together(import_api, monkeypatch):
    from modules.inventory import spoolman_import
    client, db, rows = import_api
    db.add_all([field("grade"), field("finish", entity="filament")])
    db.commit()
    rows.extend(spool(i, {"Grade": "A"}, {"Finish": "Matte"}) for i in (1, 2))
    preview = client.post("/api/spoolman/import/preview").json()
    assert preview["totals"]["custom_values"] == 3
    insert = spoolman_import._insert_spool_record

    def fail_second(session, user, values):
        if values["spoolman_spool_id"] == 2:
            first = session.query(Spool).one()
            assert first.custom_fields == {"grade": "A"} and first.filament.custom_fields == {"finish": "Matte"}
            raise RuntimeError("second spool failed")
        return insert(session, user, values)

    monkeypatch.setattr(spoolman_import, "_insert_spool_record", fail_second)
    with pytest.raises(RuntimeError, match="second spool failed"):
        client.post("/api/spoolman/import", json={"snapshot": preview["snapshot"]})
    assert db.query(Spool).count() == db.query(FilamentLibrary).count() == 0
    assert db.query(AuditLog).filter_by(action="spoolman.imported").count() == 0
