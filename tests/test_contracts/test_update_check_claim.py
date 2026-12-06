"""Claims ledger row 43 (B152): the README must describe the optional update check, not deny it."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_readme_describes_the_optional_update_check():
    assert (ROOT / "backend/modules/system/update_check.py").exists()
    readme = (ROOT / "README.md").read_text()
    assert "no update checker" not in readme.lower()
    assert readme.count("Update checks are off unless an administrator turns them on") == 2
    assert "Optional update check" in (ROOT / "FEATURES.md").read_text()
