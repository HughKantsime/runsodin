"""Run a full pip audit with dated exceptions for unused backend code."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from .npm_audit_policy import AuditError, digest, strict_json

ROOT = Path(__file__).parents[2]
# Owner approval: Shane, 2026-12-22, ODIN Dev chat ("Yes allow?" in answer to "allow the 30-day Pillow
# exception, or hold the release until Pillow publishes a fix?"). Never extend the expiry or widen the
# versions without a new approval. Remove the entry as soon as Pillow publishes a fixed version.
EXCEPTIONS = [
    {'advisory': 'GHSA-rr9w-vmjp-9cg9', 'aliases': ['CVE-2026-137940'], 'package': 'pillow',
     'versions': ['13.0.0'], 'approved_by': 'Shane', 'approved_on': '2026-12-22',
     'expires_at': '2027-01-21T00:00:00Z',
     'reason': 'ODIN never calls ImageMath, the only affected function; no fixed Pillow version exists.',
     'unused_symbol': 'ImageMath'},
]


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _strings(value) -> bool:
    return isinstance(value, list) and all(_text(item) for item in value)


def _approval_window(entry: dict) -> tuple[datetime, datetime]:
    fields = ('advisory', 'package', 'expires_at', 'approved_by', 'approved_on', 'reason', 'unused_symbol')
    if (not isinstance(entry, dict) or not all(_text(entry.get(key)) for key in fields)
            or not _strings(entry.get('versions')) or not entry['versions']
            or not _strings(entry.get('aliases'))
            or not re.fullmatch(r'GHSA(-[23456789cfghjmpqrvwx]{4}){3}', entry['advisory'])
            # The source scan looks for these bytes, so the symbol must be a plain identifier.
            or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', entry['unused_symbol'])
            or any(not re.fullmatch(r'CVE-[0-9]{4}-[0-9]{4,}', alias) for alias in entry['aliases'])):
        raise AuditError('Invalid audit exception')
    try:
        approved = datetime.combine(date.fromisoformat(entry['approved_on']), datetime.min.time(), timezone.utc)
        expires = datetime.fromisoformat(entry['expires_at'])
    except ValueError as exc:
        raise AuditError('Invalid exception dates') from exc
    if expires.utcoffset() != timedelta(0) or not timedelta(0) < expires - approved <= timedelta(days=31):
        raise AuditError('Invalid exception dates')
    return approved, expires


def _check_unused(root: Path, symbol: str) -> None:
    def unreadable(error):
        raise AuditError('Could not check backend source') from error

    backend = root / 'backend'
    for directory, children, files in os.walk(backend, onerror=unreadable):
        current = Path(directory)
        if current == backend / 'core/schema':
            children[:] = [name for name in children if not name.startswith('preserved')]
        if any((current / name).is_symlink() for name in children):
            raise AuditError('Could not check backend source')
        for name in files:
            if name.endswith('.py') and symbol.encode() in (current / name).read_bytes():
                raise AuditError('Backend source contains ' + symbol)


def _findings(report: dict, exit_code: int) -> list[tuple[dict, dict]]:
    if (not isinstance(report, dict) or 'error' in report or not isinstance(report.get('dependencies'), list)
            or not report['dependencies'] or report.get('fixes', []) != []):
        raise AuditError('Unsupported or failed audit')
    findings = []
    for dep in report['dependencies']:
        if (not isinstance(dep, dict) or 'skip_reason' in dep or not _text(dep.get('name'))
                or not _text(dep.get('version')) or not isinstance(dep.get('vulns'), list)):
            raise AuditError('Incomplete dependency audit')
        for vuln in dep['vulns']:
            if (not isinstance(vuln, dict) or not _text(vuln.get('id'))
                    or not _strings(vuln.get('aliases', [])) or not _strings(vuln.get('fix_versions'))):
                raise AuditError('Malformed vulnerability')
            findings.append((dep, vuln))
    if type(exit_code) is not int or exit_code != int(bool(findings)):
        raise AuditError('Audit process status disagrees')
    return findings


def _print_table(findings: list[tuple[dict, dict]]) -> None:
    if not findings:
        print('No known vulnerabilities found')
        return
    rows = [('Name', 'Version', 'ID', 'Fix Versions', 'Description')]
    for dep, vuln in findings:
        rows.append((dep['name'], dep['version'], vuln['id'], ', '.join(vuln['fix_versions']),
                     ' '.join(str(vuln.get('description', '')).split())))
    widths = [max(map(len, column)) for column in zip(*rows)]
    for row in rows:
        print('  '.join(value.ljust(width) for value, width in zip(row, widths)).rstrip())


def assess(report: dict, exit_code: int, exceptions: list[dict], *, now: datetime | None = None,
           root: Path = ROOT, matched: list[str] | None = None, table: bool = False,
           matched_entries: list[dict] | None = None) -> str:
    findings = _findings(report, exit_code)
    if table:
        _print_table(findings)
    windows = [(entry, *_approval_window(entry)) for entry in exceptions]
    now = now or datetime.now(timezone.utc)
    for dep, vuln in findings:
        ids = {vuln['id'], *vuln.get('aliases', [])}
        candidates = [(entry, start, end) for entry, start, end in windows
                      if dep['name'] == entry['package'] and dep['version'] in entry['versions']
                      and ids.intersection([entry['advisory'], *entry['aliases']])]
        if not candidates:
            raise AuditError('Unapproved vulnerability')
        if vuln['fix_versions']:
            raise AuditError('a fixed version exists')
        entry = next((entry for entry, start, end in candidates if start <= now < end), None)
        if entry is None:
            raise AuditError('Exception expired or not yet approved')
        _check_unused(root, entry['unused_symbol'])
        if matched is not None and entry['advisory'] not in matched:
            matched.append(entry['advisory'])
        if matched_entries is not None and entry not in matched_entries:
            matched_entries.append(entry)
    return 'pass_with_exception' if findings else 'pass'


def audit(output: Path, decision_path: Path, root: Path = ROOT, *, table: bool = False) -> int:
    decision = {'status': 'fail', 'pip_exit_code': None, 'matched_exceptions': [], 'raw_audit_sha256': None}
    if output.resolve() == decision_path.resolve():
        raise SystemExit('--output and --decision must be different files')
    decision_path.parent.mkdir(parents=True, exist_ok=True)
    # An audit error must never reuse evidence from an earlier successful run: the old decision goes first.
    decision_path.unlink(missing_ok=True)
    completed = None
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.unlink(missing_ok=True)
        command = [sys.executable, '-m', 'pip_audit', '-r', 'backend/requirements.txt',
                   '--progress-spinner', 'off', '-f', 'json', '-o', str(output.resolve())]
        completed = subprocess.run(command, cwd=root, capture_output=True, timeout=900)
        decision['pip_exit_code'] = completed.returncode
        raw = output.read_bytes()
        decision['raw_audit_sha256'] = digest(raw)
        entries = []
        status = assess(strict_json(raw), completed.returncode, EXCEPTIONS, root=root,
                        matched=decision['matched_exceptions'], table=table, matched_entries=entries)
        if status == 'pass_with_exception':
            fields = ('advisory', 'package', 'versions', 'expires_at', 'approved_by', 'approved_on')
            decision['policy_sha256'] = digest(Path(__file__).read_bytes())
            decision['exceptions'] = [{key: entry[key] for key in fields} for entry in entries]
        decision['status'] = status
        decision['reason'] = ('All vulnerabilities have approved exceptions' if decision['matched_exceptions']
                              else 'No known vulnerabilities found')
    except (AuditError, OSError, subprocess.SubprocessError) as exc:
        decision['reason'] = str(exc) if isinstance(exc, AuditError) else 'Audit execution or input failure'
        if completed is not None and completed.stderr:
            # The wrapper captures pip-audit's own words; show them when the audit did not produce a verdict.
            sys.stderr.write(completed.stderr.decode('utf-8', 'replace')[-4000:])
    # Say the result before recording it: a failed write to stdout must not leave a passing decision behind.
    print(json.dumps(decision, sort_keys=True), flush=True)
    decision_path.write_text(json.dumps(decision, sort_keys=True, indent=2) + '\n')
    return 1 if decision['status'] == 'fail' else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--decision', type=Path, required=True)
    parser.add_argument('--table', action='store_true', help='Print vulnerabilities with descriptions')
    args = parser.parse_args()
    return audit(args.output, args.decision, table=args.table)


if __name__ == '__main__':
    raise SystemExit(main())
