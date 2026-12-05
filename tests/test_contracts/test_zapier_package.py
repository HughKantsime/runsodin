"""Keep the private Zapier package and its offline tests independent of a platform install."""
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest


PACKAGE = Path(__file__).resolve().parents[2] / "integrations/zapier"


def test_private_package_has_one_pinned_runtime_dependency():
    manifest = json.loads((PACKAGE / "package.json").read_text())
    assert manifest["name"] == "odin-zapier-app"
    assert manifest["version"] == "0.1.0"
    assert manifest["private"] is True
    assert manifest["license"] == "BUSL-1.1"
    assert manifest["main"] == "index.js"
    assert manifest["scripts"]["test"] == "node --test"
    assert set(manifest["dependencies"]) == {"zapier-platform-core"}
    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["dependencies"]["zapier-platform-core"])
    assert not any(manifest.get(key) for key in ("devDependencies", "peerDependencies", "optionalDependencies"))
    assert not (PACKAGE / ".zapierapprc").exists()


def test_only_entry_point_imports_the_platform():
    requires_core = re.compile(r"""require\s*\(\s*['"]zapier-platform-core['"]\s*\)""")
    users = {path.relative_to(PACKAGE) for path in PACKAGE.rglob("*.js")
             if "node_modules" not in path.parts and requires_core.search(path.read_text())}
    assert users == {Path("index.js")}


def test_event_picker_uses_the_server_catalog():
    source = (PACKAGE / "src/app.js").read_text()
    assert "'/automation/events'" in source
    assert "dynamic: 'event_list.id.name'" in source
    assert "choices:" not in source


def test_offline_node_suite():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is unavailable")
    result = subprocess.run([node, "--test", "--test-reporter=tap"], cwd=PACKAGE,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    passed = re.search(r"^# pass (\d+)$", result.stdout, re.MULTILINE)
    assert passed and int(passed[1]) >= 14, result.stdout
    assert re.search(r"^# fail 0$", result.stdout, re.MULTILINE), result.stdout
