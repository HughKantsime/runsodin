"""Printer adapters load without the server's signing secret.

The hardware replay tests in the release validation (tests/hardware, tests/hardware_certification)
import the adapters in a process that has no JWT_SECRET_KEY. An import chain from an adapter to
core.auth fails there at collection, hours into a release validation.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = """
import importlib, pkgutil, sys
import modules.printers.adapters as package
for info in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
    importlib.import_module(info.name)
import modules.printers.services
if "core.auth" in sys.modules:
    sys.exit("an adapter or the printer services module imports core.auth")
"""


def test_printer_adapters_and_services_import_without_the_signing_secret():
    env = {key: value for key, value in os.environ.items() if key != "JWT_SECRET_KEY"}
    env["PYTHONPATH"] = str(ROOT / "backend")
    result = subprocess.run([sys.executable, "-c", CODE], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
