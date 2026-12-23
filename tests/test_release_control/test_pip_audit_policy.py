"""Offline regressions for the Python dependency release gate."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from ops.release_control import pip_audit_policy as policy

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
# Trimmed audit inputs. The vulnerable row uses the advisory recorded in B259.
CLEAN = b'{"dependencies":[{"name":"pillow","version":"13.0.0","vulns":[]}],"fixes":[]}'
PILLOW = b"""{"dependencies":[{"name":"pillow","version":"13.0.0","vulns":[{
    "id":"GHSA-rr9w-vmjp-9cg9","aliases":["CVE-2026-137940"],"fix_versions":[],
    "description":"ImageMath integer division and modulo can raise a hardware exception."
}]}],"fixes":[]}"""


@pytest.fixture
def exception():
    return {'advisory': 'GHSA-rr9w-vmjp-9cg9', 'aliases': ['CVE-2026-137940'],
            'package': 'pillow', 'versions': ['13.0.0'], 'expires_at': '2027-01-21T00:00:00Z',
            'approved_by': 'Test owner', 'approved_on': '2026-12-22',
            'reason': 'ODIN does not call ImageMath.', 'unused_symbol': 'ImageMath'}


@pytest.fixture
def root(tmp_path):
    (tmp_path / 'backend').mkdir()
    (tmp_path / 'backend/main.py').write_text('from PIL import Image\n')
    return tmp_path


def test_clean_audit_and_unapproved_pillow():
    assert policy.assess(json.loads(CLEAN), 0, policy.EXCEPTIONS) == 'pass'
    with pytest.raises(policy.AuditError, match='Unapproved'):
        policy.assess(json.loads(PILLOW), 1, [])


def test_shipped_exceptions_are_only_the_owner_approved_pillow_entry(exception, root):
    # Shane approved this one advisory for 30 days on 2026-12-22. Any other entry, version or a later
    # expiry needs a new approval, so the shipped list is pinned here field by field.
    shipped = policy.EXCEPTIONS
    assert shipped == [dict(exception, approved_by='Shane',
                            reason='ODIN never uses ImageMath, the only affected module; no fixed Pillow version exists.')]
    assert policy.assess(json.loads(PILLOW), 1, shipped, root=root, now=NOW) == 'pass_with_exception'
    # The real backend must not use the affected function.
    policy._check_unused(policy.ROOT, shipped[0]['unused_symbol'])
    with pytest.raises(policy.AuditError, match='expired'):
        policy.assess(json.loads(PILLOW), 1, shipped, root=root, now=datetime(2027, 1, 21, tzinfo=timezone.utc))
    other = json.loads(PILLOW)
    other['dependencies'][0]['version'] = '13.0.1'
    with pytest.raises(policy.AuditError, match='Unapproved'):
        policy.assess(other, 1, shipped, root=root, now=NOW)


@pytest.mark.parametrize('identifier,aliases', [
    ('GHSA-rr9w-vmjp-9cg9', []), ('CVE-2026-137940', []), ('PYSEC-2026-1', ['GHSA-rr9w-vmjp-9cg9']),
])
def test_advisory_or_alias_matches(identifier, aliases, exception, root):
    report = json.loads(PILLOW)
    report['dependencies'][0]['vulns'][0].update(id=identifier, aliases=aliases)
    assert policy.assess(report, 1, [exception], root=root, now=NOW) == 'pass_with_exception'


@pytest.mark.parametrize('when', ['2026-12-21T23:59:59Z', '2027-01-21T00:00:00Z', '2027-01-22T00:00:00Z'])
def test_exception_must_be_live(when, exception, root):
    with pytest.raises(policy.AuditError, match='expired or not yet approved'):
        policy.assess(json.loads(PILLOW), 1, [exception], root=root, now=datetime.fromisoformat(when))


@pytest.mark.parametrize('field', ['advisory', 'aliases', 'package', 'versions', 'expires_at', 'approved_by',
                                   'approved_on', 'reason', 'unused_symbol'])
def test_incomplete_exception_invalidates_even_clean_report(field, exception):
    del exception[field]
    with pytest.raises(policy.AuditError, match='Invalid audit exception'):
        policy.assess(json.loads(CLEAN), 0, [exception], now=NOW)


@pytest.mark.parametrize('field,value', [
    ('approved_by', ' '), ('approved_on', 'invalid'), ('versions', '13.0.0'), ('aliases', [None]),
    ('expires_at', '2027-01-22T00:00:01Z'), ('expires_at', '2027-01-20T00:00:00'),
    ('expires_at', '2026-12-21T00:00:00Z'),
])
def test_malformed_entry_cannot_hide_behind_valid_one(field, value, exception, root):
    with pytest.raises(policy.AuditError, match='Invalid'):
        policy.assess(json.loads(PILLOW), 1, [exception, dict(exception, **{field: value})], root=root, now=NOW)


@pytest.mark.parametrize('change', ['package', 'version', 'advisory', 'extra_vulnerability', 'extra_package'])
def test_exact_scope_only(change, exception, root):
    report = json.loads(PILLOW)
    dep = report['dependencies'][0]
    if change == 'package':
        dep['name'] = 'pillow-other'
    elif change == 'version':
        dep['version'] = '13.0.1'
    elif change == 'advisory':
        dep['vulns'][0].update(id='CVE-2026-1234', aliases=[])
    elif change == 'extra_vulnerability':
        dep['vulns'].append({'id': 'CVE-2026-1234', 'fix_versions': []})
    else:
        report['dependencies'].append(dict(dep, name='other'))
    with pytest.raises(policy.AuditError, match='Unapproved'):
        policy.assess(report, 1, [exception], root=root, now=NOW)


def test_exception_ends_when_fix_is_available(exception, root):
    report = json.loads(PILLOW)
    report['dependencies'][0]['vulns'][0]['fix_versions'] = ['13.0.1']
    with pytest.raises(policy.AuditError, match='^a fixed version exists$'):
        policy.assess(report, 1, [exception], root=root, now=NOW)


def test_only_preserved_schema_sources_are_excluded(exception, root):
    report = json.loads(PILLOW)
    preserved = root / 'backend/core/schema/preserved053/overlay'
    preserved.mkdir(parents=True)
    (preserved / 'image.py').write_text('from PIL import ImageMath\n')
    assert policy.assess(report, 1, [exception], root=root, now=NOW) == 'pass_with_exception'
    active = root / 'backend/modules/preserved053'
    active.mkdir(parents=True)
    (active / 'image.py').write_text('from PIL import ImageMath\n')
    with pytest.raises(policy.AuditError, match='ImageMath'):
        policy.assess(report, 1, [exception], root=root, now=NOW)


MISSING = object()  # pip-audit ended without writing its report (resolver or network error).


def run_audit(monkeypatch, root, raw, code):
    output, decision = root / 'pip-audit.json', root / 'decision.json'
    output.write_bytes(CLEAN)
    decision.write_text('{"status":"pass"}')

    def run(command, **kwargs):
        assert command == [sys.executable, '-m', 'pip_audit', '-r', 'backend/requirements.txt',
                           '--progress-spinner', 'off', '-f', 'json', '-o', str(output.resolve())]
        assert kwargs['cwd'] == root
        if raw is None:
            raise subprocess.TimeoutExpired(command, 900)
        if raw is not MISSING:
            output.write_bytes(raw)
        return subprocess.CompletedProcess(command, code, stderr=b'pip-audit said why')

    monkeypatch.setattr(policy.subprocess, 'run', run)
    original = policy.assess
    monkeypatch.setattr(policy, 'assess', lambda *args, **kwargs: original(*args, now=NOW, **kwargs))
    result = policy.audit(output, decision, root=root, table=True)
    return result, json.loads(decision.read_bytes())


def test_clean_decision(monkeypatch, root):
    result, decision = run_audit(monkeypatch, root, CLEAN, 0)
    assert result == 0 and decision['status'] == 'pass'
    assert decision['matched_exceptions'] == [] and decision['raw_audit_sha256'] == policy.digest(CLEAN)
    assert 'exceptions' not in decision and 'policy_sha256' not in decision


def test_every_finding_needs_its_own_live_exception(monkeypatch, root, exception):
    other = dict(exception, advisory='GHSA-2222-3333-4444', aliases=[], unused_symbol='OtherSymbol')
    report = json.loads(PILLOW)
    report['dependencies'][0]['vulns'].append({'id': other['advisory'], 'fix_versions': []})
    monkeypatch.setattr(policy, 'EXCEPTIONS', [other, exception])
    result, decision = run_audit(monkeypatch, root, json.dumps(report).encode(), 1)
    assert result == 0 and decision['status'] == 'pass_with_exception'
    assert decision['matched_exceptions'] == [exception['advisory'], other['advisory']]
    assert [entry['advisory'] for entry in decision['exceptions']] == decision['matched_exceptions']


@pytest.mark.parametrize('approved', [False, True])
def test_decision_and_table_preserve_the_finding(monkeypatch, root, capsys, exception, approved):
    monkeypatch.setattr(policy, 'EXCEPTIONS', [exception] if approved else [])
    result, decision = run_audit(monkeypatch, root, PILLOW, 1)
    assert result == (0 if approved else 1)
    assert decision['status'] == ('pass_with_exception' if approved else 'fail')
    assert decision['matched_exceptions'] == ([exception['advisory']] if approved else [])
    if approved:
        assert decision['exceptions'] == [{
            'advisory': 'GHSA-rr9w-vmjp-9cg9', 'package': 'pillow', 'versions': ['13.0.0'],
            'expires_at': '2027-01-21T00:00:00Z', 'approved_by': 'Test owner', 'approved_on': '2026-12-22',
        }]
        assert decision['policy_sha256'] == policy.digest(Path(policy.__file__).read_bytes())
    assert decision['reason'] and decision['pip_exit_code'] == 1
    assert (root / 'pip-audit.json').read_bytes() == PILLOW
    assert decision['raw_audit_sha256'] == policy.digest(PILLOW)
    table = capsys.readouterr().out
    assert 'Fix Versions' in table and 'Description' in table and 'ImageMath integer division' in table


@pytest.mark.parametrize('raw,code', [
    (None, 1), (b'{', 1), (b'{}', 0), (b'{"dependencies":[{"name":"pillow","skip_reason":"error"}]}', 0),
    (CLEAN, 1), (PILLOW, 0), (PILLOW, 2), (MISSING, 1), (MISSING, 0),
])
def test_failed_or_inconsistent_audit_replaces_prior_success(monkeypatch, root, raw, code, exception, capsys):
    monkeypatch.setattr(policy, 'EXCEPTIONS', [exception])
    result, decision = run_audit(monkeypatch, root, raw, code)
    assert result == 1
    assert decision['status'] == 'fail' and decision['reason']
    assert not decision['matched_exceptions']
    if raw is None or raw is MISSING:
        assert not (root / 'pip-audit.json').exists()
    if raw is MISSING:
        assert 'pip-audit said why' in capsys.readouterr().err


@pytest.mark.parametrize('change', [
    {'unused_symbol': 'ImageMath '}, {'unused_symbol': 'PIL.ImageMath'}, {'unused_symbol': 'caf\u00e9'},
    {'advisory': 'GHSA-0000-0000-0000'}, {'advisory': 'GHSA-rr9w-vmjp-9cg9-x'},
])
def test_malformed_symbol_or_advisory_never_passes(change, exception, root):
    with pytest.raises(policy.AuditError, match='Invalid audit exception'):
        policy.assess(json.loads(PILLOW), 1, [dict(exception, **change)], root=root, now=NOW)


def test_source_that_cannot_be_checked_fails(exception, root, tmp_path_factory):
    report = json.loads(PILLOW)
    elsewhere = tmp_path_factory.mktemp('elsewhere')
    (elsewhere / 'image.py').write_text('from PIL import ImageMath\n')
    (root / 'backend/linked').symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(policy.AuditError, match='Could not check backend source'):
        policy.assess(report, 1, [exception], root=root, now=NOW)
    (root / 'backend/linked').unlink()
    assert policy.assess(report, 1, [exception], root=root, now=NOW) == 'pass_with_exception'
    with pytest.raises(policy.AuditError, match='Could not check backend source'):
        policy.assess(report, 1, [exception], root=root / 'missing', now=NOW)


def test_stale_pass_is_removed_even_when_the_raw_path_is_unusable(monkeypatch, root):
    output, decision = root / 'pip-audit.json', root / 'decision.json'
    output.mkdir()
    decision.write_text('{"status":"pass"}')
    monkeypatch.setattr(policy.subprocess, 'run', lambda *a, **k: pytest.fail('the audit must not run'))
    assert policy.audit(output, decision, root=root) == 1
    assert json.loads(decision.read_text())['status'] == 'fail'


def test_one_path_for_both_files_is_refused(root):
    with pytest.raises(SystemExit):
        policy.audit(root / 'same.json', root / 'same.json', root=root)
    assert not (root / 'same.json').exists()


def test_gate_entrypoints_do_not_ignore_the_exit_status():
    makefile = (policy.ROOT / 'Makefile').read_text()
    line = next(line for line in makefile.splitlines() if 'ops.release_control.pip_audit_policy' in line)
    assert line.startswith('\t$(SECURITY_PYTHON) -m ') and '||' not in line and not line.rstrip().endswith('true')


def test_both_gate_entrypoints_use_policy():
    module = 'ops.release_control.pip_audit_policy'
    makefile = (policy.ROOT / 'Makefile').read_text()
    args = shlex.split(next(line for line in makefile.splitlines() if module in line))
    assert '--table' in args
    for flag in ('--output', '--decision'):
        target = args[args.index(flag) + 1]
        assert subprocess.run(['git', 'check-ignore', '-q', target], cwd=policy.ROOT).returncode == 0
    structured = (policy.ROOT / 'ops/release_control/structured_targets.py').read_text()
    assert module in structured and '"pip-audit.json"' in structured
    assert "expected.append(str((directory / 'pip-audit-decision.json')" in structured
