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
    """Every string literal a stage expression can evaluate to, as far as the syntax shows it."""
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        yield value.value
    elif isinstance(value, ast.IfExp):
        yield from literal_values(value.body)
        yield from literal_values(value.orelse)
    elif isinstance(value, ast.BoolOp):  # reported or 'Drying'
        for operand in value.values:
            yield from literal_values(operand)
    elif isinstance(value, ast.Call):  # LABELS.get(code, 'Drying')
        for argument in [*value.args, *(keyword.value for keyword in value.keywords)]:
            yield from literal_values(argument)


def stage_values(node):
    """The value expressions that an assignment gives to a variable named stage."""
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == 'stage':
                yield node.value
            elif isinstance(target, (ast.Tuple, ast.List)):  # stage, progress = 'Drying', 0
                names = [isinstance(t, ast.Name) and t.id == 'stage' for t in target.elts]
                if any(names):
                    if isinstance(node.value, (ast.Tuple, ast.List)) and len(node.value.elts) == len(names):
                        yield from (v for v, named in zip(node.value.elts, names) if named)
                    else:
                        yield node.value
    elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
        if isinstance(node.target, ast.Name) and node.target.id == 'stage' and node.value is not None:
            yield node.value
    elif isinstance(node, ast.keyword) and node.arg == 'stage':
        yield node.value


def test_stage_literals_are_found_in_every_assignment_shape():
    source = (
        "stage = 'A'\n"
        "stage = 'B' if x else 'C'\n"
        "stage = reported or 'D'\n"
        "stage = LABELS.get(code, 'E')\n"
        "stage, progress = 'F', 0\n"
        "stage: str = 'G'\n"
        "call(stage='H')\n"
        "other = 'not a stage'\n"
        "other, stage = 'also not', 'I'\n"
    )
    found = {label for node in ast.walk(ast.parse(source)) for value in stage_values(node) for label in literal_values(value)}
    assert found == set('ABCDEFGHI')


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
            for value in stage_values(node):
                for label in literal_values(value):
                    # An empty text is "no stage"; the web app shows nothing for it.
                    assert not label or label in STAGES, (path, getattr(node, 'lineno', None), label)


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
