"""Archive refusal catalogue, source census and HTTP wire format."""
import ast
import json
from pathlib import Path
from string import Formatter

import pytest
from fastapi import HTTPException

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


def check_archive_refusals(source, filename='<snippet>'):
    tree = ast.parse(source, filename)
    fields = {'message', 'detail', 'reason', 'not_settleable', 'undo_reason'}
    helpers = {'sentence', 'shared_sentence', 'not_settleable', 'move_refusal', '_spool_reason', 'dict'}
    results = {'detail', 'reason', 'refusal', 'blocked', 'unavailable'}

    def check(value):
        if isinstance(value, ast.IfExp):
            check(value.body)
            check(value.orelse)
        elif isinstance(value, ast.BoolOp):
            for part in value.values:
                check(part)
        elif isinstance(value, ast.Call):
            assert ast.unparse(value.func) in helpers, (filename, value.lineno)
        elif not isinstance(value, ast.Dict):  # Keys and keyword arguments are checked below.
            # Local helper results, plus the settlement form's no-deduction choice.
            assert ast.unparse(value) in results | {'None', 'refusal[1]', 'body.no_deduction'}, (
                filename, value.lineno, ast.unparse(value))

    def is_field(target):
        if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant):
            return target.slice.value in fields
        if isinstance(target, ast.Attribute):
            return target.attr in fields
        return isinstance(target, ast.Name) and target.id in fields | results

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = ast.unparse(node.func)
            if name == 'sentence' or (name == 'refuse' and len(node.args) == 1):
                if node.args and isinstance(node.args[0], ast.Constant):
                    assert node.args[0].value in TEMPLATES
            if name in ('HTTPException', 'refuse', 'fields') and len(node.args) >= 2:
                detail = node.args[1]
                # The released queue cursor error remains a bare string.
                if (filename == 'routes/filament_settlement.py' and name == 'HTTPException'
                        and isinstance(detail, ast.Constant) and detail.value == 'Invalid page. Reload the list of prints.'):
                    continue
                check(detail)
        if isinstance(node, ast.keyword) and node.arg in fields:
            check(node.value)
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value in fields:
                    check(value)
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(is_field(t) for t in targets):
                # Stored accounting code, not a refusal.
                if (filename == 'filament_shortfall.py' and ast.unparse(targets[0]) == 'reason'
                        and isinstance(node.value, ast.Constant) and node.value.value == 'operator_accepted_shortfall'):
                    continue
                check(node.value)
        if isinstance(node, ast.FunctionDef) and node.name in ('not_settleable', 'move_refusal', '_spool_reason'):
            for result in ast.walk(node):
                if isinstance(result, ast.Return) and result.value:
                    value = result.value
                    check(value.elts[1] if isinstance(value, ast.Tuple) else value)


@pytest.mark.parametrize('snippet', [
    "raise HTTPException(409, MESSAGE)",
    "raise HTTPException(status_code=409, detail=MESSAGE)",
    "raise HTTPException(409, ledger.SOMETHING)",
    "raise HTTPException(409, 'Spool {} is missing.'.format(spool_id))",
    "raise HTTPException(409, sentence('busy') if busy else 'Try again.')",
    "refuse('busy', ledger.SOMETHING)",
    "fields('reason', ledger.SOMETHING)",
    "exc.detail = MESSAGE",
    "payload['message'] = MESSAGE",
    *[f"dict({field}=MESSAGE)" for field in ('message', 'reason', 'not_settleable', 'undo_reason')],
    *[f"{{'{field}': MESSAGE}}" for field in ('message', 'reason', 'not_settleable', 'undo_reason')],
])
def test_refusal_checker_rejects_bypasses(snippet):
    with pytest.raises(AssertionError):
        check_archive_refusals("MESSAGE = 'Try again.'\n" + snippet)


def test_archive_refusals_use_catalogue():
    root = Path(__file__).parents[2] / 'backend/modules/archives'
    files = [root / 'settlement_data.py', *root.glob('filament_*.py'), *root.glob('routes/filament_*.py')]
    for path in files:
        check_archive_refusals(path.read_text(), str(path.relative_to(root)))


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


@pytest.mark.parametrize('status', [404, 409, 422])
def test_unknown_correction_refusal_over_http(settlement_case, monkeypatch, status):
    from modules.archives.routes import filament_correction

    def refuse_change(*args):
        raise HTTPException(status, 'The provider refused this change.')

    monkeypatch.setattr(filament_correction, 'change', refuse_change)
    client, _, identifier, _ = settlement_case
    response = client.post(f'/archives/{identifier}/undo-filament-correction')
    assert response.status_code == status
    assert response.json() == {'detail': dict(code='correction_refused', message='The provider refused this change.')}


def test_correction_permission_errors_over_http(settlement_case):
    client, _, identifier, user = settlement_case
    user['role'] = 'viewer'
    url = f'/archives/{identifier}/undo-filament-correction'
    response = client.post(url)
    assert response.status_code == 403
    assert response.json() == {'detail': 'Insufficient permissions'}
    user.clear()
    response = client.post(url)
    assert response.status_code == 401
    assert response.json() == {'detail': 'Not authenticated'}
