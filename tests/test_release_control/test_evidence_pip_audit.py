"""Offline checks for Python dependency exceptions in release evidence."""
from datetime import datetime
import hashlib
import shutil
import sys

import pytest
import yaml

from ops.release_control import mutation_workflow, pip_audit_policy as policy, practical_evidence as evidence
from ops.release_control.practical_evidence import EvidenceError, build_bundle, verify_bundle
from tests.test_release_control.test_pip_audit_policy import PILLOW, exception as pillow_exception, run_audit
from tests.test_release_control.test_practical_evidence import (
    SHA, _eligible, _expect, _promotion_files, _run, _write,
)


def _clock(monkeypatch, time):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(time).astimezone(tz)

    monkeypatch.setattr(evidence, 'datetime', Clock)


@pytest.fixture
def pip_run(tmp_path, monkeypatch, pillow_exception):
    source = _run(tmp_path, monkeypatch)
    (tmp_path / 'backend').mkdir()
    with monkeypatch.context() as audit_patch:
        audit_patch.setattr(policy, 'EXCEPTIONS', [pillow_exception])
        result, decision = run_audit(audit_patch, tmp_path, PILLOW, 1)
    assert result == 0 and decision['status'] == 'pass_with_exception'
    security = source / 'native/security'
    security.mkdir()
    (security / 'pip-audit.json').write_bytes(PILLOW)
    path = security / 'pip-audit-decision.json'
    _write(path, decision)
    _clock(monkeypatch, '2027-01-20T23:59:59Z')
    return source, path, decision


def test_nothing_is_recorded_unless_the_workflow_asks(pip_run):
    source, _, _ = pip_run
    bundle = build_bundle(source, SHA)
    assert 'python_security_exceptions' not in verify_bundle(bundle)['manifest']
    assert 'Accepted Python dependency exception' not in (bundle / 'index.html').read_text()


def test_the_workflow_asks_and_make_passes_it_on(pip_run, monkeypatch):
    workflow = yaml.safe_load((evidence.ROOT / '.github/workflows/trusted-validation.yml').read_text())
    step = next(step for step in workflow['jobs']['validate']['steps'] if step.get('name') == 'Build practical release evidence')
    assert 'RECORD_PYTHON_EXCEPTIONS=1' in step['run']
    assert '$(if $(RECORD_PYTHON_EXCEPTIONS),--record-python-exceptions,)' in (evidence.ROOT / 'Makefile').read_text()
    source, _, _ = pip_run
    monkeypatch.setattr(sys, 'argv', ['practical_evidence', 'build', '--source-run-dir', str(source),
                                      '--expected-sha', SHA, '--record-python-exceptions'])
    assert evidence.main() == 0
    assert 'python_security_exceptions' in verify_bundle(source / 'evidence')['manifest']


def test_pillow_approval_expires_at_promotion(pip_run, tmp_path, monkeypatch):
    source, path, decision = pip_run
    bundle = build_bundle(source, SHA, record_python_exceptions=True)
    manifest = verify_bundle(bundle)['manifest']
    assert manifest['python_security_exceptions'] == {
        'exceptions': decision['exceptions'], 'raw_audit_sha256': decision['raw_audit_sha256'],
        'policy_sha256': decision['policy_sha256'],
        'decision_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    assert ('<p>Accepted Python dependency exception: GHSA-rr9w-vmjp-9cg9 (pillow 13.0.0). '
            'Not vulnerability-free. Approved by Test owner on 2026-12-22. Expires 2027-01-21T00:00:00Z.</p>'
            '</body>') in (bundle / 'index.html').read_text()
    paths = _promotion_files(source, tmp_path)
    assert _eligible(source, paths)['status'] == 'eligible'
    _clock(monkeypatch, '2027-01-21T00:00:00Z')
    with pytest.raises(EvidenceError, match='SECURITY_EXCEPTION_EXPIRED: Python dependency exception expired'):
        verify_bundle(bundle)
    _expect('SECURITY_EXCEPTION_EXPIRED', _eligible, source, paths)
    monkeypatch.setattr(mutation_workflow, 'inspect_manifest', lambda *a, **kw: None)
    monkeypatch.setattr(mutation_workflow, 'copy_manifest', lambda *a, **kw: pytest.fail('unexpected tag write'))
    with pytest.raises(mutation_workflow.MutationError) as caught:
        mutation_workflow.attach_tag(repository=mutation_workflow.IMAGE_REPOSITORY, target_tag='v1.9.17',
                                     source_digest='sha256:' + 'a' * 64, evidence_dir=bundle)
    assert caught.value.code == 'SECURITY_EXCEPTION_EXPIRED'


def test_all_notices_are_escaped_and_earliest_expiry_wins(pip_run, monkeypatch):
    source, path, decision = pip_run
    second = dict(decision['exceptions'][0], advisory='GHSA-2222-3333-4444', package='a<b',
                  versions=['1&2', '3'], approved_by='A & B', expires_at='2027-01-20T12:00:00Z')
    decision['exceptions'].append(second)
    decision['matched_exceptions'].append(second['advisory'])
    _write(path, decision)
    with pytest.raises(EvidenceError, match='SECURITY_EXCEPTION_EXPIRED'):
        build_bundle(source, SHA, record_python_exceptions=True)
    _clock(monkeypatch, '2027-01-20T11:59:59Z')
    bundle = build_bundle(source, SHA, record_python_exceptions=True)
    page = (bundle / 'index.html').read_text()
    assert page.count('<p>Accepted Python dependency exception:') == 2
    assert 'GHSA-2222-3333-4444 (a&lt;b 1&amp;2, 3). Not vulnerability-free. Approved by A &amp; B' in page
    _clock(monkeypatch, second['expires_at'])
    _expect('SECURITY_EXCEPTION_EXPIRED', verify_bundle, bundle)


@pytest.mark.parametrize('record', [False, True])
@pytest.mark.parametrize('change', [
    {'exceptions': []}, {'policy_sha256': None}, {'matched_exceptions': ['GHSA-rr9w-vmjp-9cg9']},
    {'matched_exceptions': None}, {'matched_exceptions': ''}, None,
])
def test_pass_must_be_clean(pip_run, record, change):
    source, path, _ = pip_run
    decision = {'status': 'pass'}
    if change is not None:
        decision.update(matched_exceptions=[])
        decision.update(change)
    _write(path, decision)
    with pytest.raises(EvidenceError, match='EVIDENCE_INVALID: pip audit decision is not passing'):
        build_bundle(source, SHA, record_python_exceptions=record)


@pytest.mark.parametrize('record', [False, True])
def test_matched_advisories_must_be_in_order(pip_run, record):
    source, path, decision = pip_run
    second = dict(decision['exceptions'][0], advisory='GHSA-2222-3333-4444')
    decision['exceptions'].append(second)
    decision['matched_exceptions'].insert(0, second['advisory'])
    _write(path, decision)
    with pytest.raises(EvidenceError, match='EVIDENCE_INVALID: pip audit decision is not passing'):
        build_bundle(source, SHA, record_python_exceptions=record)


@pytest.mark.parametrize('record', [False, True])
@pytest.mark.parametrize('raw', [
    '{"status":"fail","status":"pass","matched_exceptions":[]}',
    '{"status":"pass","matched_exceptions":[],"value":NaN}',
])
def test_decision_requires_strict_json(pip_run, record, raw):
    source, path, _ = pip_run
    path.write_text(raw)
    with pytest.raises(EvidenceError, match='EVIDENCE_INVALID: pip audit decision is not passing'):
        build_bundle(source, SHA, record_python_exceptions=record)


@pytest.mark.parametrize('record', [False, True])
@pytest.mark.parametrize('change', [
    {'status': 'fail'}, {'exceptions': []}, {'policy_sha256': 123}, {'raw_audit_sha256': 'bad'},
    {'exceptions': [{}]}, {'exceptions': 'wrong type'}, {'exceptions': [None]},
    {'matched_exceptions': []}, {'matched_exceptions': 'GHSA-rr9w-vmjp-9cg9'}, None,
])
def test_malformed_or_failed_decision_is_rejected(pip_run, change, record):
    source, path, decision = pip_run
    if change is None:
        del decision['exceptions']
    else:
        decision.update(change)
    _write(path, decision)
    with pytest.raises(EvidenceError, match='EVIDENCE_INVALID: pip audit decision is not passing'):
        build_bundle(source, SHA, record_python_exceptions=record)


@pytest.mark.parametrize('change', [
    {'advisory': 'GHSA-0000-0000-0000'}, {'expires_at': '2027-02-30T00:00:00Z'},
    {'expires_at': '2027-01-21T00:00:00'}, {'versions': []}, {'approved_by': 42}, {'extra': True},
])
def test_malformed_exception_is_rejected(pip_run, change):
    source, path, decision = pip_run
    decision['exceptions'][0].update(change)
    _write(path, decision)
    with pytest.raises(EvidenceError, match='EVIDENCE_INVALID: pip audit decision is not passing'):
        build_bundle(source, SHA)


@pytest.mark.parametrize('record', [False, True])
def test_changed_raw_audit_is_rejected(pip_run, record):
    source, path, _ = pip_run
    _write(path.with_name('pip-audit.json'), {})
    with pytest.raises(EvidenceError, match='EVIDENCE_INVALID: Security exception is not bound to audit evidence'):
        build_bundle(source, SHA, record_python_exceptions=record)


@pytest.mark.parametrize('key', ['decision_sha256', 'raw_audit_sha256', 'extra'])
def test_verification_rechecks_binding_and_closed_schema(pip_run, key):
    source, _, _ = pip_run
    bundle = build_bundle(source, SHA, record_python_exceptions=True)
    manifest = verify_bundle(bundle)['manifest']
    manifest['python_security_exceptions'][key] = '0' * 64
    data = evidence.canonical_json(manifest)
    (bundle / 'manifest.json').write_bytes(data)
    (bundle / 'manifest.sha256').write_text(hashlib.sha256(data).hexdigest() + '  manifest.json\n')
    _expect('EVIDENCE_INVALID', verify_bundle, bundle)


def test_python_and_npm_exceptions_coexist(pip_run, monkeypatch):
    source, path, decision = pip_run
    _clock(monkeypatch, '2026-10-18T12:00:00Z')
    decision['exceptions'][0].update(approved_on='2026-10-01', expires_at='2026-10-25T00:00:00Z')
    _write(path, decision)
    raw = path.with_name('npm-audit.json')
    _write(raw, {'fixture': 'full audit'})
    _write(path.with_name('npm-audit-decision.json'), {
        'status': 'pass_with_exception', 'advisory': 'GHSA-vfj7-8cjw-p6xm',
        'expires_at': '2026-10-19T00:00:00Z', 'policy_sha256': 'a' * 64,
        'raw_audit_sha256': hashlib.sha256(raw.read_bytes()).hexdigest(),
    })
    manifest = verify_bundle(build_bundle(source, SHA, record_python_exceptions=True))['manifest']
    assert manifest['security_exception']['advisory'] == 'GHSA-vfj7-8cjw-p6xm'
    assert manifest['python_security_exceptions']['exceptions'] == decision['exceptions']


def test_clean_pip_decision_only_changes_inventory(tmp_path, monkeypatch):
    source = _run(tmp_path, monkeypatch)
    bundle = build_bundle(source, SHA)
    original = (bundle / 'manifest.json').read_bytes()
    shutil.rmtree(bundle)
    _write(source / 'native/security/pip-audit-decision.json', {'status': 'pass', 'matched_exceptions': []})
    manifest = verify_bundle(build_bundle(source, SHA, record_python_exceptions=True))['manifest']
    manifest['files'] = [item for item in manifest['files'] if item['path'] != 'native/security/pip-audit-decision.json']
    assert evidence.canonical_json(manifest) == original
