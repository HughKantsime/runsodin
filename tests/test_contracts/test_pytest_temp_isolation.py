"""Exercise pytest session cleanup in real, overlapping processes."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[2]
PROBE = ROOT / "tests/fixtures/temp_isolation/probe.py"


def _run(root, role, *options):
    env = dict(os.environ, TMPDIR=str(root), TEMP_PROBE=role)
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_DEBUG_TEMPROOT", None)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(PROBE), "--rootdir", str(ROOT),
         "-p", "no:cacheprovider", "-q", "-s", "-o", "tmp_path_retention_policy=failed",
         "-o", "tmp_path_retention_count=1", *options],
        cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=25,
    )
    assert result.returncode == (1 if role == "fail" else 0), result.stdout
    path = next(line.removeprefix("probe path: ") for line in result.stdout.splitlines()
                if line.startswith("probe path: "))
    return Path(path), result.stdout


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
