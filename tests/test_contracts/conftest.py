"""Shared conftest for contract tests.

Contract tests run without a live backend, but importing backend modules
(e.g. `from core.dependencies import ...`) triggers module-level code that
requires JWT_SECRET_KEY. Provide a safe test value so contract tests
don't depend on shell env.
"""

import os
import sys
from pathlib import Path

# Ensure backend/ is on sys.path for `from core.x import y` style imports.
_BACKEND = Path(__file__).resolve().parents[2] / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

# Provide a test JWT secret if one isn't set. Contract tests never mint
# real tokens with this — it's only consumed at import time. Using the
# same value across tests keeps cached module state consistent.
os.environ.setdefault("JWT_SECRET_KEY", "test-key-for-contract-tests-only")
# TestClient speaks plain HTTP; Secure cookies would never be sent back.
os.environ.setdefault("COOKIE_SECURE", "false")


import pytest

from tests.test_contracts import _bootstrap_postgres
from tests.test_contracts._bootstrap_template import template as _bootstrap_template


def pytest_configure(config):
    config.addinivalue_line("markers", "real_bootstrap: exercise the real schema migration path")


@pytest.fixture(scope="module")
def unpacked_old_sources():
    """The process keeps one unpacked copy of each old release. Unpack them before a
    test moves the temporary folder into its own, which pytest deletes after it."""
    import importlib
    from core.schema import preserved029

    for path in sorted(Path(preserved029.__file__).parents[1].glob("preserved*/integrity.py")):
        importlib.import_module(f"core.schema.{path.parent.name}.integrity").check_package()


@pytest.fixture
def restore_temp_root(unpacked_old_sources, tmp_path, monkeypatch):
    from modules.system import restore_artifacts

    root = tmp_path / "tmp"
    root.mkdir()
    monkeypatch.setattr(restore_artifacts.tempfile, "tempdir", str(root))
    monkeypatch.setattr(restore_artifacts, "_POSIX_TEMP_DIRS", (root,))
    return root


@pytest.fixture(scope="session", autouse=True)
def _build_bootstrap_template(tmp_path_factory):
    # Session scope precedes per-test monkeypatches, including the first test's.
    if os.getenv("ODIN_TEST_BOOTSTRAP") != "real":
        _bootstrap_template.build(tmp_path_factory.mktemp("bootstrap"))


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef):
    # Only these module fixtures own a private server with room for both
    # the template and verification database. A URL alone never authorizes DROP.
    outcome = yield
    if (not outcome.excinfo and getattr(fixturedef.func, "__name__", None) == "pg_engine"
            and fixturedef.func.__module__ in {
                "tests.test_contracts.test_education_classes_migration",
                "tests.test_contracts.test_file_print_record",
            }):
        _bootstrap_postgres.register(outcome.get_result())


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    _bootstrap_template.item = item
    try:
        yield
    finally:
        _bootstrap_template.item = None


def pytest_terminal_summary(terminalreporter):
    if os.getenv("ODIN_TEST_BOOTSTRAP_DEBUG"):
        for dialect, copies, bypasses in (
            ("SQLite", _bootstrap_template.copies, _bootstrap_template.bypasses),
            ("PostgreSQL", _bootstrap_template.pg_copies, _bootstrap_template.pg_bypasses),
        ):
            terminalreporter.write_line(f"{dialect} bootstrap copies: {sum(copies.values())}")
            terminalreporter.write_line(f"{dialect} bootstrap real calls by file: {bypasses.most_common()}")
        terminalreporter.write_line(f"PostgreSQL bootstrap failures by reason: {_bootstrap_postgres.failures.most_common()}")


def pytest_collection_modifyitems(config, items):
    """Qualified-source checks marked preserved029_bundle run only against the bundle."""
    from tests.test_contracts._preserved029_target import running_against_bundle
    if running_against_bundle():
        return
    deselected = [item for item in items if item.get_closest_marker("preserved029_bundle")]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = [item for item in items if not item.get_closest_marker("preserved029_bundle")]


@pytest.fixture(scope="session", autouse=True)
def _clear_rate_limits():
    """Contract tests own their state and must never discover/restart a live server.

    Override the live integration suite's fixture only within this subtree.
    Individual owned HTTP fixtures reset their own limiter when necessary.
    """
    yield


@pytest.fixture(autouse=True)
def _startup_providers(monkeypatch):
    """Mirror app startup provider registration (no routes, no database).

    Contract tests mount bare routers without running module registration, so
    routes that require startup-registered services (queue staging, timelapse
    media) would otherwise fail closed with 503. Each test
    gets its own registry copy; tests needing an absent provider remove it.
    """
    from core.registry import registry
    monkeypatch.setattr(registry, "_providers", dict(registry._providers))
    from modules.archives.timelapse_media_provider import TimelapseMediaService
    from modules.jobs.queue_creation_provider import QueueCreationService
    # Only stateless request-path services; valuation/accounting providers stay
    # opt-in because their absence is a tested, distinct code path.
    for name, factory in (("QueueCreationProvider", QueueCreationService),
                          ("TimelapseMediaProvider", TimelapseMediaService)):
        if not registry.has_provider(name):
            registry.register_provider(name, factory())


@pytest.fixture
def tier_license(tmp_path, monkeypatch):
    """Install a REAL signed license through the production verifier.

    A throwaway Ed25519 issuer key is generated per test and substituted for
    the embedded vendor public key (the only seam: the vendor private key is
    not available); the license file is written to a per-test LICENSE_DIR and
    read back by license_manager exactly as in production. Returns
    ``install(tier, **payload_overrides) -> LicenseInfo``; ``install(None)``
    removes the file (Community).
    """
    import base64
    import json as _json
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import license_manager as lm

    issuer = Ed25519PrivateKey.generate()
    monkeypatch.setattr(lm, "ODIN_PUBLIC_KEY", issuer.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode())
    license_dir = tmp_path / "signed-license"
    license_dir.mkdir()
    monkeypatch.setattr(lm, "LICENSE_DIR", str(license_dir))
    for name in ("ODIN_LICENSE_FILE", "ODIN_REQUIRE_LICENSE_BINDING", "ODIN_LICENSE_READ_ONLY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(lm, "_cached_license", None)
    monkeypatch.setattr(lm, "_cached_mtime", 0)

    def install(tier="pro", **overrides):
        path = license_dir / lm.LICENSE_FILENAME
        if tier is None:
            path.unlink(missing_ok=True)
        else:
            payload = {"tier": tier, "licensee": f"Contract test {tier}", "expires_at": "2099-01-01", **overrides}
            raw = _json.dumps(payload).encode()
            lm.save_license_file(base64.urlsafe_b64encode(raw).decode() + "." +
                                 base64.urlsafe_b64encode(issuer.sign(raw)).decode())
        lm._cached_license = None
        lm._cached_mtime = 0
        info = lm.get_license()
        assert tier is None or (info.valid and info.tier == tier), info.error
        return info

    return install


@pytest.fixture
def pro_license(tier_license):
    """A signed Pro license (orders, products, analytics, maintenance, branding)."""
    return tier_license("pro")


@pytest.fixture
def enterprise_license(tier_license):
    """A signed Enterprise license (adds audit export and MQTT event republish)."""
    return tier_license("enterprise")


@pytest.fixture
def education_license(tier_license):
    """A signed Education license (multi-user, job approval, groups, quotas)."""
    return tier_license("education")

@pytest.fixture(autouse=True)
def _join_dispatch_background_threads(monkeypatch):
    """Join smart-plug background threads started under configure_dispatch before
    monkeypatch restores module globals, so no thread outlives its test."""
    yield
    import sys
    support = sys.modules.get("tests.test_contracts.dispatch_test_support")
    if support is not None:
        support.join_background_threads()


_STATE_MACHINE = str(_BACKEND / "modules" / "jobs" / "state_machine.py")
# Runtime writers allowed besides the state machine (mirrors the static census allowlist).
_STATUS_WRITERS = {
    _STATE_MACHINE,
    # bootstrap repair of legacy enum casing (status=LOWER(status)), not a transition
    str(_BACKEND / "core" / "schema" / "migrations" / "001_legacy_columns.py"),
}
_LIBRARY_PARTS = (os.sep + "site-packages" + os.sep, os.sep + "sqlalchemy" + os.sep, os.sep + "lib" + os.sep + "python")


def _unauthorised_writer():
    """The backend code that issued the current write without an allowed writer on
    its stack (None when an allowed writer -- or test code itself -- issued it)."""
    frame = sys._getframe(2)
    backend = []
    while frame is not None:
        filename = frame.f_code.co_filename
        if filename != __file__ and not any(part in filename for part in _LIBRARY_PARTS):
            if not filename.startswith(str(_BACKEND)):
                break  # reached test code
            if filename in _STATUS_WRITERS:
                return None
            backend.append(f"{filename}:{frame.f_lineno}")
        frame = frame.f_back
    return backend[-1] if backend else None  # the outermost product frame names the caller


@pytest.fixture(autouse=True)
def _job_status_runtime_census(request):
    """Every contract test: product code writes jobs.status only through the state machine.

    SQLite connections opened during the test trace every statement (raw DBAPI
    monitor paths included), and Job.status assignments on persistent rows are
    observed; a write whose issuing frame is backend code outside
    modules/jobs/state_machine.py fails the test. Test code's own fixture writes
    are not product writes and are ignored.
    """
    from sqlalchemy import event, inspect as orm_inspect
    from sqlalchemy.engine import Engine
    from sqlalchemy.pool import Pool
    from tests.test_contracts.job_census import sql_status_writes
    violations, active = [], [True]

    def trace(statement):
        if not active[0]:
            return  # a later test's connection reuse: this test's census is over
        lowered = statement.lower()
        if "jobs" in lowered and "status" in lowered and sql_status_writes(statement):
            origin = _unauthorised_writer()
            if origin is not None:
                violations.append((origin, " ".join(statement.split())[:160]))

    def attach(dbapi_connection, *_):
        # Every DBAPI connection a test uses: new ones (connect) and pooled ones
        # opened before the test, e.g. by module or session engines (checkout).
        if hasattr(dbapi_connection, "set_trace_callback"):
            dbapi_connection.set_trace_callback(trace)

    def on_status(target, value, oldvalue, initiator):
        if orm_inspect(target).persistent:
            origin = _unauthorised_writer()
            if origin is not None:
                violations.append((origin, f"Job.status = {value!r}"))

    from modules.jobs.models import Job
    event.listen(Engine, "connect", attach)
    event.listen(Pool, "checkout", attach)
    event.listen(Job.status, "set", on_status)
    try:
        yield violations
    finally:
        event.remove(Engine, "connect", attach)
        event.remove(Pool, "checkout", attach)
        event.remove(Job.status, "set", on_status)
        # Disable, never detach: set_trace_callback(None) from this thread on a connection a
        # background thread is executing on (e.g. the Spoolman outbox delivery an archive event
        # starts) deadlocks: that thread holds SQLite's connection mutex and waits for the GIL
        # to run the callback, while this thread holds the GIL inside sqlite3_trace_v2.
        active[0] = False
    assert violations == [], f"jobs.status written outside the state machine: {violations}"


_TESTS_DIR = str(Path(__file__).resolve().parents[1]) + os.sep
_BACKEND_DIR = str(_BACKEND) + os.sep
_BACKEND_TESTS_DIR = str(_BACKEND / "tests") + os.sep


def _test_defined(value):
    """True when value is a callable defined in a test module (a test double).

    Judged by the defining module's file, not code.co_filename: pytest's
    assertion-rewrite cache can carry a stale co_filename from another checkout.
    """
    for candidate in (value, getattr(value, "__wrapped__", None), getattr(value, "__func__", None)):
        if candidate is None or not hasattr(candidate, "__code__"):
            continue
        module = sys.modules.get(getattr(candidate, "__module__", None) or "")
        # Resolved: a module imported through a "tests/../backend" path entry is a backend
        # module, not a test module, although its raw __file__ starts with the tests folder.
        # realpath, not normpath: it follows symlinks before removing "..", as the file system does.
        filename = getattr(module, "__file__", None) or ""
        if filename and os.path.realpath(filename).startswith((_TESTS_DIR, _BACKEND_TESTS_DIR)):
            return True
    return False


_REPORTED_LEAKS = set()
# id(double) -> (double, the value the patched target held before). Filled by the
# MonkeyPatch.setattr wrapper below for the current test; cleared after its teardown.
_INSTALLED = {}


def _record_monkeypatch_setattr():
    from _pytest.monkeypatch import MonkeyPatch, notset
    original = MonkeyPatch.setattr
    if getattr(original, "_records_doubles", False):
        return

    def setattr(self, *args, **kwargs):
        before = len(self._setattr)
        result = original(self, *args, **kwargs)
        if len(self._setattr) > before:
            target, name, oldval = self._setattr[-1]
            value = getattr(target, name, notset)
            if oldval is not notset and callable(value) and _test_defined(value):
                _INSTALLED[id(value)] = (value, oldval)
        return result
    setattr._records_doubles = True
    MonkeyPatch.setattr = setattr


_record_monkeypatch_setattr()


def _leaked_test_doubles():
    """Rebind, or report, backend module attributes still holding a test double.

    A module first imported inside a monkeypatch window binds the double through a
    plain ``from x import name``; monkeypatch restores x but not that importer. When
    the double came from this test's monkeypatch, the importer gets the value the
    patched target held before (exactly what an import outside the window binds).
    Anything else is reported once, against the test that left it behind.
    """
    leaks = []
    for name, module in list(sys.modules.items()):
        filename = getattr(module, "__file__", None) or ""
        if not filename.startswith(_BACKEND_DIR) or filename.startswith(_BACKEND_TESTS_DIR):
            continue
        namespace = vars(module)
        for attr, value in list(namespace.items()):
            if not callable(value) or not _test_defined(value):
                continue
            original = value
            seen = {id(value)}
            while True:  # the same target patched twice: follow back to the pre-test value
                installed = _INSTALLED.get(id(original))
                if installed is None or installed[0] is not original:
                    break
                original = installed[1]
                if id(original) in seen:  # patches that point at each other: report, never loop
                    original = value
                    break
                seen.add(id(original))
            if original is not value and not (callable(original) and _test_defined(original)):
                namespace[attr] = original
                continue
            key = (name, attr, id(value))
            if key not in _REPORTED_LEAKS:
                _REPORTED_LEAKS.add(key)  # blame the test that leaked it, once
                leaks.append(f"{name}.{attr}")
    return leaks


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """After every fixture is torn down, no backend module may still hold a test double."""
    outcome = yield
    try:
        outcome.get_result()
        leaks = _leaked_test_doubles()
    finally:
        _INSTALLED.clear()
    if leaks:
        pytest.fail("test double outlived its test in backend module(s): " + ", ".join(sorted(leaks)), pytrace=False)


@pytest.fixture(autouse=True)
def _audit_evidence_directory(tmp_path, monkeypatch):
    """Contracts own their audit keys/anchors; never use the installation volume."""
    monkeypatch.setenv('ODIN_AUDIT_KEY_DIR', str(tmp_path / 'audit-evidence'))


@pytest.fixture(autouse=True)
def _kobra_s1_sending(request, monkeypatch):
    """Kobra S1 sending is off by default in the product. The S1 suites test it switched on;
    every other test (and `test_kobra_s1_sending_switch.py`) runs with the product default."""
    name = request.module.__name__.rsplit('.', 1)[-1]
    on = name.startswith(('test_kobra_s1_', 'test_kobra_dispatch_support', 'test_anycubic_lan')) \
        or '_s1_' in request.node.name
    if on and name != 'test_kobra_s1_sending_switch':
        monkeypatch.setenv('ODIN_KOBRA_S1_SENDING', '1')
    else:
        monkeypatch.delenv('ODIN_KOBRA_S1_SENDING', raising=False)
