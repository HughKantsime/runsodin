"""Printer stage names sent by the server must have a web translation."""
import ast
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PRINTERS = ROOT / 'backend/modules/printers'
STAGES = set(json.loads((ROOT / 'frontend/src/utils/printStages.json').read_text()))
SQL_STAGE = re.compile(r"\bprint_stage\s*=\s*'((?:''|[^'])*)'", re.IGNORECASE)


def test_mqtt_stage_labels():
    tree = ast.parse((PRINTERS / 'monitors/mqtt_telemetry.py').read_text())
    maps = {
        target.id: ast.literal_eval(node.value)
        for node in tree.body if isinstance(node, ast.Assign)
        for target in node.targets if isinstance(target, ast.Name)
        and target.id in ('STAGE_MAP', 'ACTIVE_STAGE_LABELS')
    }
    labels = set(maps['STAGE_MAP'].values())
    assert labels <= STAGES
    assert set(maps['ACTIVE_STAGE_LABELS'].values()) <= STAGES
    assert not {label for label in labels if len(label) > 40}


def literal_values(value):
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        yield value.value
    elif isinstance(value, ast.IfExp):
        yield from literal_values(value.body)
        yield from literal_values(value.orelse)


def sql_labels(source):
    return {label.replace("''", "'") for label in SQL_STAGE.findall(source)}


def test_printer_stage_assignments_and_sql():
    for path in PRINTERS.rglob('*'):
        if path.suffix not in ('.py', '.sql') or path.name.startswith('test_') or path.stem.endswith('_test'):
            continue
        folders = path.relative_to(PRINTERS).parent.parts
        if any(part in ('test', 'tests') or part.startswith('preserved') for part in folders):
            continue
        source = path.read_text()
        if path.suffix == '.sql':
            assert sql_labels(source) <= STAGES, path
            continue
        for node in ast.walk(ast.parse(source, filename=str(path))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert sql_labels(node.value) <= STAGES, (path, node.lineno)
            if isinstance(node, ast.Assign):
                is_stage = any(isinstance(t, ast.Name) and t.id == 'stage' for t in node.targets)
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
                is_stage = isinstance(node.target, ast.Name) and node.target.id == 'stage'
            elif isinstance(node, ast.keyword):
                is_stage = node.arg == 'stage'
            else:
                continue
            if is_stage:
                for label in literal_values(node.value):
                    assert label in STAGES, (path, node.lineno, label)


def test_cc2_stage_names():
    # The CC2 monitor writes state.title() rather than assigning a literal to stage.
    tree = ast.parse((PRINTERS / 'parsing/elegoo_cc2.py').read_text())
    classify = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'classify')
    states = {
        value.value.title()
        for node in ast.walk(classify) if isinstance(node, ast.Return)
        for value in ast.walk(node) if isinstance(value, ast.Constant)
        and isinstance(value.value, str) and value.value.isupper()
    }
    assert states
    assert states <= STAGES
