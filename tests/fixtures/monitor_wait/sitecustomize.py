"""Loaded only on the monitor subprocess test's PYTHONPATH."""
import signal
import sys


def show_imports(signum, frame):
    print(" ".join(sorted(sys.modules)), flush=True)


signal.signal(signal.SIGUSR1, show_imports)
