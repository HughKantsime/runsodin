"""Give concurrent pytest sessions independent cleanup in both test trees."""
from pathlib import Path
import shutil
import tempfile

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    # pytest's tmpdir plugin reads this option during its own pytest_configure.
    # Leave caller-supplied bases and bases set by the other conftest alone.
    if config.option.basetemp is None:
        base = Path(tempfile.mkdtemp(prefix="op.")).resolve()
        config.option.basetemp = str(base)
        config.pluginmanager.register(_PrivateTemp(base))


class _PrivateTemp:
    def __init__(self, base):
        self.base = base

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_sessionfinish(self, session):
        # Wait for pytest to finish writing progress and its terminal summary.
        yield
        if session.exitstatus == 0:
            shutil.rmtree(self.base)
        else:
            reporter = session.config.pluginmanager.get_plugin("terminalreporter")
            if reporter is not None:
                reporter.write_line(f"Retained pytest temp folder: {self.base}")
