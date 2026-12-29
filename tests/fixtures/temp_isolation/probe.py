"""Run only by explicit path from test_pytest_temp_isolation."""
import os
from pathlib import Path
import time

import pytest


def test_temp(tmp_path):
    base = tmp_path.parent
    print(f"probe path: {tmp_path}", flush=True)
    role = os.environ["TEMP_PROBE"]
    if role == "A":
        until = time.monotonic() + 14
        while time.monotonic() < until:
            assert base.is_dir(), f"active pytest base disappeared: {base}"
            time.sleep(0.1)
        assert base.is_dir()
    elif role == "D":
        time.sleep(5)
    elif role == "pass":
        assert "PYTEST_DEBUG_TEMPROOT" not in os.environ
        assert Path(os.environ["TMPDIR"]).resolve() == base.parent
    elif role == "fail":
        pytest.fail("intentional probe failure")
