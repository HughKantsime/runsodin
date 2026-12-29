"""Give concurrent pytest sessions independent cleanup in both test trees."""
from pathlib import Path
import tempfile
import warnings

import pytest
from _pytest.pathlib import rm_rf


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    # Run after tmpdir even for initial conftests. During collection pytest
    # replays this hook for late conftests with the factory already installed.
    manager = config.pluginmanager
    if config.option.basetemp is not None or manager.hasplugin("odin-private-temp"):
        return

    factory = getattr(config, "_tmp_path_factory", None)
    # Both private fields must exist and still be unset. Never switch bases
    # after another plugin has received a path.
    if (not isinstance(factory, pytest.TempPathFactory)
            or getattr(factory, "_basetemp", False) is not None
            or getattr(factory, "_given_basetemp", False) is not None):
        manager.register(_UnavailableTemp(), "odin-private-temp")
        return

    base = Path(tempfile.mkdtemp(prefix="op.")).resolve()
    config.option.basetemp = str(base)
    factory._given_basetemp = base
    manager.register(_PrivateTemp(base), "odin-private-temp")


class _UnavailableTemp:
    def pytest_terminal_summary(self, terminalreporter):
        terminalreporter.write_line("Private pytest temp folder unavailable (unknown or in-use factory)")


class _PrivateTemp:
    def __init__(self, base):
        self.base = base
        self.finished = False

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_sessionfinish(self, session):
        # Wait for pytest to finish writing progress and its terminal summary.
        outcome = yield
        self.finished = True
        factory = getattr(session.config, "_tmp_path_factory", None)
        if (session.exitstatus or outcome.excinfo) and getattr(factory, "_basetemp", None) == self.base:
            self._report(session.config, "Retained pytest temp folder")
        else:
            self._cleanup(session.config)

    def pytest_unconfigure(self, config):
        if not self.finished:  # e.g. --help configures plugins without starting a session.
            self._cleanup(config)

    def _cleanup(self, config):
        # rm_rf can warn as well as raise, including under -W error.
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                rm_rf(self.base)
            if not self.base.exists():
                return
        except Exception:
            pass
        self._report(config, "Could not remove pytest temp folder")

    def _report(self, config, message):
        reporter = config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(f"{message}: {self.base}")
