"""Keep the local ODIN trigger installable and its offline behavior tests in the repo suite."""
import json
from pathlib import Path
import re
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
    support = subprocess.run([node, "-p", "process.features.typescript || ''"],
                             check=True, capture_output=True, text=True)
    if not support.stdout.strip():
        print("Node.js cannot run native TypeScript tests. Skipping the ODIN trigger package tests.")
        pytest.skip("Native TypeScript support is unavailable")
    result = subprocess.run([node, "--test", "--test-reporter=tap"], cwd=PACKAGE,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    passed = re.search(r"^# pass (\d+)$", result.stdout, re.MULTILINE)
    assert passed and int(passed[1]) >= 14, result.stdout
    assert re.search(r"^# fail 0$", result.stdout, re.MULTILINE), result.stdout


@pytest.mark.parametrize("summary", ["", "# pass 0\n# fail 0", "# pass 13\n# fail 0", "# pass 14\n# fail 1"])
def test_node_contract_rejects_incomplete_results(monkeypatch, summary):
    monkeypatch.setattr(shutil, "which", lambda _: "node")

    def run(args, **kwargs):
        output = summary if "--test" in args else "strip"
        return subprocess.CompletedProcess(args, 0, stdout=output, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(AssertionError):
        test_offline_node_suite()


def test_node_without_typescript_prints_skip(monkeypatch, capsys):
    monkeypatch.setattr(shutil, "which", lambda _: "node")
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout="\n", stderr=""))
    with pytest.raises(pytest.skip.Exception):
        test_offline_node_suite()
    assert "TypeScript" in capsys.readouterr().out


def test_readme_explains_shared_registration_in_copied_workflows():
    readme = (PACKAGE / "README.md").read_text()
    limits = readme.partition("## Known limits")[2].lower()
    assert all(term in limits for term in ("static data", "registration", "re-activate both"))
