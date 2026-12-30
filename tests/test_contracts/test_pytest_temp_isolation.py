"""Exercise pytest session cleanup in real, overlapping processes."""
from concurrent.futures import ThreadPoolExecutor
from configparser import ConfigParser
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
PROBE = ROOT / "tests/fixtures/temp_isolation/probe.py"
START_PLUGIN = "tests.fixtures.temp_isolation.check_start"


def _invoke(root, role, *args, cwd=ROOT, expected=0):
    env = dict(os.environ, TMPDIR=str(root), TEMP_PROBE=role, PYTHONPATH=str(ROOT))
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_DEBUG_TEMPROOT", None)
    if role == "locked":
        env["PYTHONWARNINGS"] = "error"
    # Allow over a minute beyond A's 14 s poll for startup and shutdown.
    # Passing depends on the folders used, never on exact process timing.
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--rootdir", str(ROOT),
         "-p", "no:cacheprovider", "-q", "-s", "-o", "tmp_path_retention_policy=failed",
         "-o", "tmp_path_retention_count=1", *args],
        cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90,
    )
    assert result.returncode == expected, result.stdout
    return result.stdout


def _run(root, role, *options):
    expected = 1 if role in ("fail", "crash", "used") else 0
    if role in ("late", "used"):
        output = _invoke(root, role, "-c", ROOT / "pytest.ini", "-p", START_PLUGIN,
                         "--pyargs", "tests.fixtures.temp_isolation.probe", cwd=root, expected=expected)
    else:
        output = _invoke(root, role, PROBE, *options, expected=expected)
    path = next(line.removeprefix("probe path: ") for line in output.splitlines()
                if line.startswith("probe path: "))
    return Path(path), output


def test_overlapping_sessions_keep_their_own_base(tmp_path):
    # X finishes but lingers before exit. A can reuse X's number, then X's
    # atexit drops A's lock. D holds a higher number while C triggers cleanup.
    with ThreadPoolExecutor(max_workers=4) as pool:
        x = pool.submit(_run, tmp_path, "X")
        time.sleep(1.5)
        a = pool.submit(_run, tmp_path, "A")
        time.sleep(5)
        d = pool.submit(_run, tmp_path, "D")
        time.sleep(2)
        c = pool.submit(_run, tmp_path, "C")
        bases = [future.result()[0].parent for future in (a, x, d, c)]

    assert len(set(bases)) == 4, bases
    for base in bases:
        assert base.parent == tmp_path.resolve()
        assert base.name.startswith("op.")


def test_passing_session_cleans_up_and_failure_reports_retained_files(tmp_path):
    passed, _ = _run(tmp_path, "pass")
    assert not passed.parent.exists()
    assert not list(tmp_path.glob("op.*"))

    failed, output = _run(tmp_path, "fail")
    assert "intentional probe failure" in output
    assert failed.is_dir()
    assert failed.parent.parent == tmp_path.resolve()
    assert failed.parent.name.startswith("op.")
    assert output.splitlines().count(f"Retained pytest temp folder: {failed.parent}") == 1


def test_explicit_basetemp_is_left_to_caller(tmp_path):
    given = tmp_path / "given"
    passed, _ = _run(tmp_path, "pass", f"--basetemp={given}")
    assert passed.parent == given.resolve()
    assert given.is_dir()
    assert not passed.exists()
    assert not list(tmp_path.glob("op.*"))


def test_late_conftest_redirects_unused_factory(tmp_path):
    path, _ = _run(tmp_path, "late")
    assert path.parent.parent == tmp_path.resolve()
    assert path.parent.name.startswith("op.")
    assert not list(tmp_path.glob("pytest-of-*"))


def test_late_conftest_leaves_in_use_factory_alone(tmp_path):
    path, output = _run(tmp_path, "used")
    assert f"original base: {path.parent}" in output
    assert output.count("Private pytest temp folder unavailable") == 1
    assert "Retained pytest temp folder" not in output
    assert not list(tmp_path.glob("op.*"))


def test_missing_factory_is_reported_without_creating_a_base(tmp_path):
    output = _invoke(tmp_path, "missing", PROBE, "-p", "no:tmpdir", "--collect-only")
    assert output.count("Private pytest temp folder unavailable") == 1
    assert not list(tmp_path.glob("op.*"))


def test_unused_base_is_not_reported_on_empty_selection(tmp_path):
    output = _invoke(tmp_path, "empty", PROBE, "-k", "no_match", expected=5)
    assert "Retained pytest temp folder" not in output
    assert not list(tmp_path.glob("op.*"))


def test_cleanup_reports_unremovable_directory_without_warning(tmp_path):
    try:
        path, output = _run(tmp_path, "locked", "-W", "error")
        assert (path.parent / "locked").is_dir()
        assert output.splitlines().count(f"Could not remove pytest temp folder: {path.parent}") == 1
        assert "PytestWarning" not in output
    finally:
        for locked in tmp_path.glob("op.*/locked"):
            locked.chmod(0o700)


def test_help_leaves_no_private_folder(tmp_path):
    output = _invoke(tmp_path, "help", PROBE, "--help")
    assert "--basetemp" in output
    assert not list(tmp_path.glob("op.*"))


def test_sessionfinish_crash_retains_base(tmp_path):
    path, output = _run(tmp_path, "crash")
    assert "intentional finish crash" in output
    assert path.parent.is_dir()
    # The crash can leave pytest's progress dot without a line end in front of this text.
    assert output.count(f"Retained pytest temp folder: {path.parent}\n") == 1


def test_probe_timeout_allows_a_minute_beyond_the_poll(tmp_path):
    with patch.object(subprocess, "run") as run:
        run.return_value.returncode = 0
        _invoke(tmp_path, "A", PROBE)
    assert run.call_args.kwargs["timeout"] >= 14 + 60


def test_backend_conftest_uses_private_base(tmp_path):
    output = _invoke(tmp_path, "backend", "-p", START_PLUGIN, "--collect-only", "backend/tests")
    base = Path(next(line.removeprefix("original base: ") for line in output.splitlines()
                     if line.startswith("original base: ")))
    assert base.parent == tmp_path.resolve()
    assert base.name.startswith("op.")


def test_repo_tmp_path_retention_settings():
    config = ConfigParser()
    config.read(ROOT / "pytest.ini")
    assert config["pytest"]["tmp_path_retention_policy"] == "failed"
    assert config["pytest"]["tmp_path_retention_count"] == "1"
