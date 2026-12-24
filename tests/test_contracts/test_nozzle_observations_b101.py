"""B101: malformed stored installed_nozzles, display_nozzles type safety, shared rack mask/id rules."""
import json
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from modules.printers.monitors import nozzle_observations
from modules.printers.nozzle_capability import display_nozzles, known_nozzle_misfit


@pytest.mark.parametrize("required", [None, 0, -1, True, "unknown", "nan", "inf"])
def test_missing_or_invalid_file_nozzle_never_excludes(required):
    assert known_nozzle_misfit(required, {"installed_nozzles": [{"diameter": 0.6}]}) is None


@pytest.mark.parametrize("reported", [None, [], {}, "broken", "null", "{}", 1, [{"side": "rack", "diameter": 0.6}],
                                      [{"diameter": 0.6}, None], [{"diameter": 0.6}, {"diameter": None}],
                                      [{"diameter": 0.6}, {"diameter": 0.8, "present": False}]])
def test_unknown_or_incomplete_report_never_uses_configured_diameter(reported):
    printer = SimpleNamespace(installed_nozzles=reported, nozzle_diameter=0.6, api_type="moonraker")
    assert known_nozzle_misfit(0.4, printer) is None


@pytest.mark.parametrize("diameter,expected", [(0.4, None), (0.4005, None), (0.405, "0.405"), (0.6, "0.6")])
def test_fixed_nozzle_uses_dispatch_tolerance(diameter, expected):
    rows = [{"side": "single", "diameter": diameter, "present": True}, {"side": "rack", "diameter": 0.4}]
    assert known_nozzle_misfit(0.4, {"model": "P1S", "installed_nozzles": json.dumps(rows)}) == expected


@pytest.mark.parametrize("right,expected", [(None, None), (0.6, "0.6"), (0.4, None)])
def test_dual_model_needs_a_report_for_each_extruder(right, expected):
    from modules.printers.models import Printer
    rows = [{"extruder": 1, "side": "left", "diameter": 0.6}]
    if right is not None:
        rows.append({"extruder": 0, "side": "right", "diameter": right})
    printer = Printer(machine_type="O1D", model="P1S", installed_nozzles=rows)
    assert known_nozzle_misfit(0.4, printer) == expected
    assert known_nozzle_misfit(0.4, {"model": "H2D", "installed_nozzles": json.dumps(rows)}) == expected


def test_duplicate_extruder_does_not_complete_a_dual_report():
    rows = [{"extruder": 1, "diameter": 0.6}] * 2
    assert known_nozzle_misfit(0.4, {"machine_type": "H2D", "installed_nozzles": rows}) is None
    assert known_nozzle_misfit(0.4, {"machine_type": "P1S", "installed_nozzles": rows[:1]}) == "0.6"


def test_either_fixed_nozzle_can_fit_but_rack_selection_is_left_to_dispatch():
    printer = SimpleNamespace(model="H2D", installed_nozzles=[
        {"side": "left", "diameter": 0.6}, {"side": "right", "diameter": 0.4}])
    assert known_nozzle_misfit(0.4, printer) is None
    assert known_nozzle_misfit(0.8, printer) == "0.4, 0.6"
    printer.model = "H3C"
    assert known_nozzle_misfit(0.8, printer) is None


def _make_db(installed_nozzles_raw, *, model="H3C", machine_type="H3C", slot_count=9):
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE printers ("
        "id INTEGER PRIMARY KEY, installed_nozzles TEXT, machine_type TEXT, model TEXT, slot_count INTEGER)"
    )
    conn.execute(
        "CREATE TABLE filament_slots ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, printer_id INTEGER, filament_type TEXT, slot_number INTEGER, tray_observation TEXT)"
    )
    conn.execute(
        "INSERT INTO printers(id, installed_nozzles, machine_type, model, slot_count) VALUES(1, ?, ?, ?, ?)",
        (installed_nozzles_raw, machine_type, model, slot_count),
    )
    conn.commit()
    return conn


@pytest.mark.parametrize("stored_raw", [
    json.dumps([None, 7, "bad", ["nested"], {"side": "rack"}, {"side": "rack", "nozzle_id": 16, "position": 1, "diameter": 0.4}]),
    json.dumps({"not": "a list"}),
    json.dumps(42),
    "{not valid json",
], ids=["mixed-non-objects", "dict-instead-of-list", "int-instead-of-list", "invalid-json"])
def test_persist_skips_non_object_stored_installed_nozzles_for_rack(stored_raw):
    conn = _make_db(stored_raw, model="H3C", machine_type="H3C")
    monitor = SimpleNamespace(
        printer_id=1,
        _state={},
        _reported_model="H3C",
        _pending_installed_nozzles={
            17: {"side": "rack", "nozzle_id": 17, "position": 2, "diameter": 0.6, "present": True},
        },
        _pending_rack_filaments={},
    )
    nozzle_observations.persist(conn, monitor)
    saved = json.loads(conn.execute("SELECT installed_nozzles FROM printers WHERE id=1").fetchone()[0])
    assert all(isinstance(row, dict) for row in saved)
    by_id = {row["nozzle_id"]: row for row in saved}
    assert 17 in by_id and by_id[17]["position"] == 2
    if stored_raw.startswith("["):
        assert 16 in by_id and by_id[16]["position"] == 1


@pytest.mark.parametrize("stored_raw", [
    json.dumps([None, "oops", 99, {"side": "single"}, {"extruder": 0, "side": "single", "diameter": 0.4}]),
    json.dumps("not-a-list"),
], ids=["mixed-non-objects", "string-instead-of-list"])
def test_persist_skips_non_object_stored_installed_nozzles_for_fixed(stored_raw):
    conn = _make_db(stored_raw, model="P1S", machine_type="P1S", slot_count=4)
    monitor = SimpleNamespace(
        printer_id=1,
        _state={},
        _reported_model="P1S",
        _pending_installed_nozzles={
            0: {"extruder": 0, "side": "single", "diameter": 0.6, "present": True},
        },
        _pending_rack_filaments={},
    )
    nozzle_observations.persist(conn, monitor)
    saved = json.loads(conn.execute("SELECT installed_nozzles FROM printers WHERE id=1").fetchone()[0])
    assert saved == [{"extruder": 0, "side": "single", "diameter": 0.6, "present": True}]


@pytest.mark.parametrize("bad_rows", [None, 123, "bad", {"side": "rack", "position": 1}, True])
@pytest.mark.parametrize("rack", [False, True])
def test_display_nozzles_tolerates_non_list(bad_rows, rack):
    assert display_nozzles(bad_rows, rack=rack) == []


def test_display_nozzles_type_checks_position_before_sorting():
    malformed = [
        None,
        "bad",
        7,
        {"side": "rack", "nozzle_id": 16, "position": "1", "stat": 129},
        {"side": "rack", "nozzle_id": 17, "position": True, "stat": 129},
        {"side": "rack", "nozzle_id": 18, "position": 1.5, "stat": 129},
        {"side": "rack", "nozzle_id": 19, "position": None, "stat": 129},
        {"side": "rack", "nozzle_id": 20, "position": [2], "stat": 129},
        {"side": "rack", "nozzle_id": 21, "position": 3, "stat": 129, "diameter": 0.4},
        {"side": "rack", "nozzle_id": 22, "position": 1, "stat": 161, "diameter": 0.6},
    ]
    result = display_nozzles(malformed, rack=True)
    assert [row["position"] for row in result] == [1, 3]
    assert all("stat" not in row for row in result)


@pytest.mark.parametrize("mask,ids", [
    (0, {16, 17, 18}),
    (-1, {16, 17, 18}),
    (True, {16, 17, 18}),
    ((1 << 16) | (1 << 17) | (1 << 25), {16, 17, 25}),
    ((1 << 16) | (1 << 17) | (1 << 18), {15, 16, 17}),
    ((1 << 16) | (1 << 17) | (1 << 18), set()),
], ids=["mask-zero", "mask-negative", "mask-bool", "id-above-24", "id-below-16", "empty-ids"])
def test_rack_mask_and_ids_rule_refused_in_both_complete_and_rack_only(mask, ids):
    rows = [{"id": i} for i in sorted(ids)]
    assert nozzle_observations._valid_rack_mask_and_ids(mask, ids) is False
    assert nozzle_observations._complete_rack_ids(mask, rows, ids, None) == set()

    # In observe(), an invalid mask (0) or id (>24) must not be treated as rack_only_mask,
    # so it must not trigger the rack-only DB lookup for stored models.
    db_called = []

    @contextmanager
    def fake_get_db():
        db_called.append(True)
        yield _make_db(None, model=None, machine_type=None)

    monitor = SimpleNamespace(printer_id=1, name="P", _state={})
    status = SimpleNamespace(mqtt_retained=False, report_age_seconds=0)
    runtime = SimpleNamespace(
        time=SimpleNamespace(time=lambda: 1000.0),
        get_db=fake_get_db,
        log=SimpleNamespace(warning=lambda *a, **k: None),
    )
    packet = {"device": {"nozzle": {"exist": mask, "info": rows}}}
    nozzle_observations.observe(monitor, packet, status, runtime)
    assert db_called == []
    assert getattr(monitor, "_pending_rack_ids", None) is None
