"""The test-double leak guard in conftest.py ends when two patches point at each other."""
import signal
import sys
import types
from pathlib import Path

import pytest

_CONFTEST = str(Path(__file__).with_name("conftest.py"))


def _guard():
    for module in list(sys.modules.values()):
        if getattr(module, "__file__", None) == _CONFTEST and hasattr(module, "_leaked_test_doubles"):
            return module
    raise AssertionError("the contract conftest module is not loaded")


def _first(*args, **kwargs):
    return "first"


def _second(*args, **kwargs):
    return "second"


@pytest.fixture
def backend_module(monkeypatch):
    guard = _guard()
    module = types.ModuleType("zz_leak_guard_probe")
    module.__file__ = guard._BACKEND_DIR + "zz_leak_guard_probe.py"
    module.helper = len  # a value no test defined
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


_LIMIT_SECONDS = 30  # far above a busy parallel run; an endless loop still ends here


def _run_with_alarm(guard):
    def too_slow(signum, frame):
        raise AssertionError(f"_leaked_test_doubles did not return within {_LIMIT_SECONDS} seconds")

    previous_handler = signal.signal(signal.SIGALRM, too_slow)
    previous_timer = signal.setitimer(signal.ITIMER_REAL, _LIMIT_SECONDS)
    try:
        return guard._leaked_test_doubles()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        if previous_timer[0]:  # hand back a timer someone else had running
            signal.setitimer(signal.ITIMER_REAL, *previous_timer)


def test_patches_that_point_at_each_other_are_reported_not_followed_forever(backend_module, monkeypatch):
    guard = _guard()
    monkeypatch.setattr(backend_module, "helper", _first)
    monkeypatch.setattr(backend_module, "helper", _second)
    monkeypatch.setattr(backend_module, "helper", _first)  # _first now records _second as its predecessor

    leaks = _run_with_alarm(guard)

    assert "zz_leak_guard_probe.helper" in leaks
    assert backend_module.helper is _first  # reported, not rebound


def test_a_target_patched_twice_still_gets_its_value_from_before_the_test(backend_module, monkeypatch):
    guard = _guard()
    importer = types.ModuleType("zz_leak_guard_importer")
    importer.__file__ = guard._BACKEND_DIR + "zz_leak_guard_importer.py"
    monkeypatch.setitem(sys.modules, importer.__name__, importer)
    monkeypatch.setattr(backend_module, "helper", _first)
    monkeypatch.setattr(backend_module, "helper", _second)
    importer.helper = _second  # what "from zz_leak_guard_probe import helper" binds inside the window
    backend_module.helper = len  # the patched target itself is back to its value

    leaks = _run_with_alarm(guard)

    assert "zz_leak_guard_importer.helper" not in leaks
    assert importer.helper is len
