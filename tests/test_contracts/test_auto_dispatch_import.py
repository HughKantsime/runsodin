"""Auto-dispatch on IDLE reaches the real dispatcher for every monitor.

Bambu (mqtt_printer) and PrusaLink used `import printer_dispatch`, a module that
does not exist; the ImportError was caught and logged, so AUTO_DISPATCH=true
never dispatched on those printers. Moonraker already used the right import.
"""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.test_contracts.test_education_review_workflow import review_db


@pytest.fixture(autouse=True)
def settings_database(review_db, monkeypatch):
    monkeypatch.setattr("core.db.engine", review_db.get_bind())


BACKEND = Path(__file__).resolve().parents[2] / "backend"


def test_no_backend_module_imports_the_nonexistent_printer_dispatch_module():
    offenders = []
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(BACKEND).parts
        if rel[:2] == ("core", "schema") and len(rel) > 2 and rel[2].startswith("preserved"):
            continue  # frozen historical bundles under core/schema, never imported at runtime
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import) and any(a.name == "printer_dispatch" for a in node.names):
                offenders.append(f"{path.relative_to(BACKEND)}:{node.lineno}")
            if isinstance(node, ast.ImportFrom) and node.module == "printer_dispatch":
                offenders.append(f"{path.relative_to(BACKEND)}:{node.lineno}")
    assert not offenders, offenders


@pytest.mark.parametrize("module_name, cls_name", [
    ("modules.printers.monitors.mqtt_printer", "PrinterMonitor"),
    ("modules.printers.monitors.prusalink_monitor", "PrusaLinkMonitorThread"),
])
def test_try_dispatch_calls_attempt_dispatch(monkeypatch, module_name, cls_name):
    import importlib
    module = importlib.import_module(module_name)
    from modules.printers import dispatch
    calls = []
    monkeypatch.setattr(dispatch, "attempt_dispatch", lambda printer_id: calls.append(printer_id))
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    warnings = []
    monkeypatch.setattr(module.log, "warning", lambda *a, **k: warnings.append(a))
    monitor = SimpleNamespace(printer_id=42, name="test-printer")
    # The monitor passes its bound method to the pending print registry for replay.
    monitor._try_dispatch = getattr(module, cls_name)._try_dispatch.__get__(monitor)
    monitor._try_dispatch()
    assert calls == [42]
    assert not warnings


def test_attempt_dispatch_is_a_no_op_with_auto_dispatch_off(monkeypatch):
    from modules.printers import dispatch
    monkeypatch.delenv("AUTO_DISPATCH", raising=False)
    looked_up = []
    monkeypatch.setattr(dispatch, "_scheduled_candidates", lambda *a, **k: looked_up.append(a) or [])
    monkeypatch.setattr(dispatch, "dispatch_job", lambda *a, **k: pytest.fail("dispatched with AUTO_DISPATCH off"))
    dispatch.attempt_dispatch(42)
    assert looked_up == []


@pytest.mark.parametrize("value, expected", [("true", True), ("TRUE", True), ("false", False), ("0", False), ("", False)])
def test_attempt_dispatch_honours_the_flag_value(monkeypatch, value, expected):
    from modules.printers import dispatch
    monkeypatch.setenv("AUTO_DISPATCH", value)
    looked_up = []
    monkeypatch.setattr(dispatch, "_scheduled_candidates", lambda *a, **k: looked_up.append(a) or [])
    monkeypatch.setattr(dispatch, "dispatch_job", lambda *a, **k: pytest.fail("no job was offered"))
    dispatch.attempt_dispatch(42)
    assert bool(looked_up) is expected
