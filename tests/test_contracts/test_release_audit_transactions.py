"""Mutation checks for the release's caller-owned audit boundary recognizer."""
from pathlib import Path
import pytest
import re
from tests.test_contracts.release_audit_contract import (
    BIOMETRIC, MOONRAKER, MQTT, NOTIFICATIONS, PROTOCOLS, RECOVERY, STARTUP, caller_owned_audit_is_atomic,
)

ROOT = Path(__file__).resolve().parents[2] / 'backend'


def sources_for(key):
    return {p: (ROOT / p).read_text() for p in {key[0], *PROTOCOLS[key]}}


@pytest.mark.parametrize('key', list(PROTOCOLS))
def test_live_helper_and_callers_keep_audit_in_the_mutation_transaction(key):
    assert caller_owned_audit_is_atomic(key, sources_for(key))


@pytest.mark.parametrize('key', list(PROTOCOLS))
def test_helper_cannot_commit_early(key):
    sources = sources_for(key)
    # Biometric audit keeps the returned entry to set its timestamp.
    mutated, count = re.subn(r'^( +)(?:\w+ = )?log_audit\(', r'\1db.commit()\n\g<0>',
                             sources[key[0]], flags=re.M)
    assert count > 0
    sources[key[0]] = mutated
    assert not caller_owned_audit_is_atomic(key, sources)


@pytest.mark.parametrize('key,path', [(k,p) for k,paths in PROTOCOLS.items() for p in paths])
def test_each_caller_must_commit_the_same_session(key, path):
    sources = sources_for(key)
    before, after = 'db.commit()', 'other_session.commit()'
    if path in (RECOVERY, STARTUP):
        before, after = 'as db, db.begin():', 'as db, other_session.begin():'
    elif path == MOONRAKER:
        before, after = 'engine.begin() as conn:', 'other_engine.begin() as conn:'
    elif path in (MQTT, NOTIFICATIONS):
        before, after = 'conn.commit()', 'other_connection.commit()'
    assert before in sources[path]
    sources[path] = sources[path].replace(before, after)
    assert not caller_owned_audit_is_atomic(key, sources)


@pytest.mark.parametrize('replacement', [
    '        return _audit(db, row, action, now, age)',
    '        _audit(db, row, action, now, age)\n        if age > 0:\n            return',
], ids=['return-audit', 'conditional-return'])
def test_biometric_return_before_commit(replacement):
    key = (BIOMETRIC, '_audit')
    sources = sources_for(key)
    audit = '        _audit(db, row, action, now, age)'
    assert sources[BIOMETRIC].count(audit) == 1
    sources[BIOMETRIC] = sources[BIOMETRIC].replace(audit, replacement)
    assert not caller_owned_audit_is_atomic(key, sources)


@pytest.mark.parametrize('after_commit', [
    '        return None, outcome',
    '    return (record if outcome == "pending" else None), outcome',
    '    if plan is not None:',
], ids=['send-failed', 'send-confirmed', 'observed-outcome'])
def test_moonraker_finish_requires_each_caller_commit(after_commit):
    path = 'modules/printers/moonraker_controls.py'
    key = (path, '_finish')
    sources = sources_for(key)
    assert caller_owned_audit_is_atomic(key, sources)
    boundary = f'db.commit()\n{after_commit}'
    assert sources[path].count(boundary) == 1
    sources[path] = sources[path].replace(boundary, f'db.flush()\n{after_commit}')
    assert not caller_owned_audit_is_atomic(key, sources)


@pytest.mark.parametrize('mutated_call', [
    '        return settle(db, archive_id, body, user)\n        db.commit()',
    '        if True:\n            return settle(db, archive_id, body, user)\n        db.commit()',
    *[f'        {header}:\n            result = settle(db, archive_id, body, user)\n'
      '            return result\n        db.commit()'
      for header in ('if ready', 'while ready', 'for item in items', 'async for item in items',
                     'with context', 'async with context')],
    '        try:\n            result = settle(db, archive_id, body, user)\n'
    '            return result\n        finally:\n            pass\n        db.commit()',
], ids=['direct-return-before-commit', 'branch-return-before-commit', 'if', 'while', 'for',
        'async-for', 'with', 'async-with', 'try'])
def test_unreachable_commit_after_return_does_not_satisfy_audit_census(mutated_call):
    """B129 part 2: audit-commit census stops scanning at return so unreachable commits fail."""
    key = ('modules/archives/filament_settlement.py', 'settle')
    route = 'modules/archives/routes/filament_settlement.py'
    sources = sources_for(key)
    original = '        result = settle(db, archive_id, body, user)\n        db.commit()'
    assert original in sources[route]
    if 'async ' in mutated_call:
        sources[route] = sources[route].replace('def settle_filament(', 'async def settle_filament(')
    sources[route] = sources[route].replace(original, mutated_call, 1)
    assert not caller_owned_audit_is_atomic(key, sources)


@pytest.mark.parametrize("path, function, callee", [
    ("routes_oidc", "_resolve_oidc_user", "groups.synchronize"),
    ("oidc_groups", "synchronize", "apply_user_updates"),
    ("user_access", "apply_user_updates", "revoke_owner_grants"),
])
def test_group_role_change_keeps_the_callers_transaction(path, function, callee):
    import ast
    from tests.test_contracts.release_audit_contract import _calls
    tree = ast.parse((ROOT / "modules/organizations" / (path + ".py")).read_text())
    helper = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == function)
    calls = _calls(helper, callee)
    assert calls and all(ast.unparse(call.args[0]) == "db" for call in calls)
    assert not _calls(helper, "db.commit") and not _calls(helper, "db.rollback")
