import os
import time

import pytest


@pytest.fixture(scope="session", autouse=True)
def _clear_rate_limits():
    """Override the live suite's backend restart for these local probes."""


def pytest_sessionfinish():
    if os.environ.get("TEMP_PROBE") == "crash":
        raise RuntimeError("intentional finish crash")


def pytest_unconfigure():
    if os.environ.get("TEMP_PROBE") == "X":
        # Widen the gap between pytest's session cleanup and its atexit handlers.
        time.sleep(4)
