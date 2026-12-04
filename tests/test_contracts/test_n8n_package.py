"""Keep the local ODIN trigger installable and its offline behavior tests in the repo suite."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


PACKAGE = Path(__file__).resolve().parents[2] / "integrations/n8n"


def test_private_package_declares_buildable_entry_points():
    manifest = json.loads((PACKAGE / "package.json").read_text())
    assert manifest["name"] == "n8n-nodes-odin"
    assert manifest["private"] is True
    assert not manifest.get("dependencies")
    assert "n8n-workflow" in manifest["peerDependencies"]
    config = json.loads((PACKAGE / "tsconfig.json").read_text())
    output = Path(config["compilerOptions"]["outDir"])
    for kind, suffix in (("credentials", ".credentials.js"), ("nodes", ".node.js")):
        entry, = manifest["n8n"][kind]
        assert entry.endswith(suffix)
        source = Path(entry).relative_to(output).with_suffix(".ts")
        assert source.parts[0] in config["include"]
        assert (PACKAGE / source).is_file()
        if kind == "nodes":
            assert (PACKAGE / source.parent / "odin.svg").is_file()


def test_event_picker_uses_a_loader():
    source = (PACKAGE / "nodes/OdinTrigger/OdinTrigger.node.ts").read_text()
    assert "loadOptionsMethod: 'loadEvents'" in source
    assert "options:" not in source


def test_offline_node_suite():
    """Includes sending a new event through the picker with no n8n installation."""
    node = shutil.which("node")
    if not node:
        print("Node.js is unavailable. Skipping the ODIN trigger package tests.")
        pytest.skip("Node.js is unavailable")
    subprocess.run([node, "--test"], cwd=PACKAGE, check=True)
