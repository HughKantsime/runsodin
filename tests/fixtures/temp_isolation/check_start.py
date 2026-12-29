"""Loaded with -p to inspect the tmpdir factory before collection."""
import os


def pytest_sessionstart(session):
    config = session.config
    factory = config._tmp_path_factory
    role = os.environ["TEMP_PROBE"]
    if role in ("late", "used"):
        assert not config.pluginmanager.hasplugin(str(config.rootpath / "tests/conftest.py"))
        assert factory._given_basetemp is None
    if role in ("backend", "used"):
        print(f"original base: {factory.getbasetemp()}", flush=True)
