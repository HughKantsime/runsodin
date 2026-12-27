"""Archive refusal catalogue, source census and HTTP wire format."""
import ast
import json
from pathlib import Path
from string import Formatter

from core import filament_ledger
from modules.archives.refusal_texts import TEMPLATES
from tests.test_contracts.test_archive_filament_settlement import (
    archive_case, manual, post, preview, query, review_db, settlement_case, write,
)


def test_web_fixture_matches_catalogue():
    fixture = Path(__file__).parents[1] / 'fixtures/filament_refusals.json'
    assert len(set(TEMPLATES.values())) == len(TEMPLATES)
    assert json.loads(fixture.read_text()) == {
        key: dict(template=value, params=sorted(name for _, name, _, _ in Formatter().parse(value) if name))
        for key, value in TEMPLATES.items()
    }


def has_sentence(node):
    return any(isinstance(v, ast.Constant) and isinstance(v.value, str) and ' ' in v.value
               for v in ast.walk(node))


def test_archive_refusals_use_catalogue():
    root = Path(__file__).parents[2] / 'backend/modules/archives'
    files = [root / 'settlement_data.py', *root.glob('filament_*.py'), *root.glob('routes/filament_*.py')]
    for path in files:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func)
                if name == 'sentence' or (name == 'refuse' and len(node.args) == 1):
                    if isinstance(node.args[0], ast.Constant):
                        assert node.args[0].value in TEMPLATES
                if name in ('HTTPException', 'refuse'):
                    # The released queue cursor error remains a bare string.
                    if path.parent.name == 'routes' and len(node.args) == 2 and isinstance(node.args[1], ast.Constant):
                        assert node.args[1].value == 'Invalid page. Reload the list of prints.'
                        continue
                    assert not any(isinstance(arg, (ast.Constant, ast.JoinedStr)) for arg in node.args[1:])
            if isinstance(node, ast.keyword) and node.arg in ('message', 'detail', 'reason', 'not_settleable', 'undo_reason'):
                assert not has_sentence(node.value), (path, node.lineno)
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value in ('message', 'reason', 'not_settleable', 'undo_reason'):
                        assert not has_sentence(value), (path, node.lineno)
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ('reason', 'refusal', 'blocked')
                                                   for t in node.targets):
                assert not has_sentence(node.value), (path, node.lineno)
        for function in tree.body:
            if isinstance(function, ast.FunctionDef) and function.name in ('not_settleable', 'move_refusal', '_spool_reason'):
                for node in ast.walk(function):
                    if isinstance(node, ast.Return):
                        assert not has_sentence(node), (path, node.lineno)


def test_ledger_conflicts_map_to_templates():
    tree = ast.parse(Path(filament_ledger.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func) in (
                'CorrectionConflict', 'InvalidSettlementEvidence', 'InvalidSettlementBalance'):
            source = node.args[0]
            if isinstance(source, ast.Call) and isinstance(source.func, ast.Attribute) and source.func.attr == 'format':
                source = source.func.value
            assert isinstance(source, ast.Name) and getattr(filament_ledger, source.id) in TEMPLATES.values()


def test_settlement_refusals_over_http(settlement_case):
    case = settlement_case
    row = manual(case, 50)
    response = post(case, entries=[dict(spool_id=7099, grams=40)], counted_usage_ids=[row])
    assert response.status_code == 409
    assert response.json()['detail'] == dict(
        code='manual_usage_exceeds', text='manual_usage_exceeds', params={'spool_id': 7099},
        message='The manual use you counted already took more from spool 7099 than this print used. Untick a row or correct the grams.')
    write(case, "UPDATE print_archives SET print_job_id=NULL")
    for data in [preview(case).json(), case[0].get(f'/archives/{case[2]}').json()]:
        assert data['not_settleable_text'] == 'missing_print' and data['not_settleable_params'] == {}
        assert data['not_settleable'] == 'This archive has no physical print record. An administrator must review it before its filament can be settled.'
    assert post(case).json()['detail'] == dict(code='not_settleable', text='missing_print', params={},
                                               message=data['not_settleable'])


def test_invalid_balance_matches_preview_and_ledger(settlement_case):
    case = settlement_case
    write(case, 'UPDATE spools SET remaining_weight_g=:value WHERE id=7100', {'value': float('inf')})
    shown = preview(case).json()
    message = 'Spool 7100 has an invalid balance. Correct or weigh the spool, then try again.'
    assert shown['not_settleable'] == message and shown['not_settleable_text'] == 'invalid_balance'
    assert shown['not_settleable_params'] == {'spool_id': 7100}
    response = post(case, entries=[dict(spool_id=7100, grams=40)])
    assert response.status_code == 409
    assert response.json()['detail'] == dict(code='invalid_balance', text='invalid_balance',
                                             params={'spool_id': 7100}, message=message)


def test_existing_deduction_keeps_grams_and_time_separate(settlement_case):
    case = settlement_case
    entries = [dict(spool_id=7099, grams=12.50)]
    assert post(case, entries=entries).status_code == 200
    write(case, "UPDATE print_archives SET accounting_state='unresolved'")
    at = str(query(case, 'SELECT used_at FROM spool_usage WHERE spool_id=7099')[0][0])
    response = post(case, entries=entries)
    assert response.status_code == 409
    assert response.json()['detail'] == dict(code='already_deducted', text='deduction_evidence',
        params=dict(grams='12.5', used_at=at), message=f"Filament for this print was already deducted (12.5 g, {at}). "
        "Choose 'Keep the existing deduction' to close it.")


def test_validation_and_released_error_shapes(settlement_case):
    case = settlement_case
    for response, key in [(post(case, entries=[{}]), 'invalid_settlement'),
                          (case[0].post(f'/archives/{case[2]}/correct-filament', json={}), 'invalid_correction')]:
        assert response.status_code == 422
        assert response.json()['detail'] == dict(code='invalid_request', text=key, params={}, message=TEMPLATES[key])
    assert post(case).json()['detail'] == dict(code='settlement_refused', text='choose_spool', params={},
                                               message='Name at least one spool, or choose a reason for no deduction')
    case[3]['role'] = 'viewer'
    assert post(case).json()['detail'] == 'Insufficient permissions'
