"""Keep lxml out of the server and exercise PDF generation without it."""
import ast
from pathlib import Path
import re
import subprocess
import sys

BACKEND = Path(__file__).resolve().parents[2] / "backend"


def test_requirements_do_not_include_lxml():
    requirements = (BACKEND / "requirements.txt").read_text(encoding="utf-8")
    # Any requirement line that names lxml, however it is written (a pin, a path, a URL), not a comment.
    assert not re.search(r"^[^#\n]*\blxml\b", requirements, re.MULTILINE | re.IGNORECASE)


def test_backend_does_not_import_lxml():
    for path in BACKEND.rglob("*.py"):
        relative = path.relative_to(BACKEND)
        if relative.as_posix().startswith("core/schema/preserved"):
            continue
        # A developer's virtualenv under backend/ is not ODIN code.
        if {"site-packages", ".venv", "venv", "node_modules"} & set(relative.parts):
            continue
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            elif (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
                  and isinstance(node.args[0].value, str)
                  and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("import_module", "__import__")):
                names = [node.args[0].value]
            else:
                continue
            for name in names:
                # Also catches defusedxml.lxml and importlib.import_module("lxml.etree").
                assert "lxml" not in name.split("."), f"{relative}:{node.lineno} imports {name}"


def test_pdf_with_bundled_font_without_lxml():
    program = """
import importlib.abc
import sys

class BlockLxml(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "lxml" or fullname.startswith("lxml."):
            raise ImportError(fullname)

sys.meta_path.insert(0, BlockLxml())
from fpdf import FPDF

pdf = FPDF()
pdf.add_font("Invoice", "", sys.argv[1])
pdf.add_page()
pdf.set_font("Invoice", size=12)
pdf.cell(text="Invoice 123")
assert not any(name == "lxml" or name.startswith("lxml.") for name in sys.modules)
sys.stdout.buffer.write(pdf.output())
"""
    font = BACKEND / "modules/orders/fonts/NotoSans-Regular.ttf"
    result = subprocess.run([sys.executable, "-c", program, font], capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert result.stdout.startswith(b"%PDF")
