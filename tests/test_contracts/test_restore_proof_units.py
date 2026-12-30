"""Offline native proof supervision. Workers are disposable Python processes."""
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from ops.database_parity import restore_proof_support as support
from ops.database_parity import restore_proof_units as jobs
from ops.database_parity import run_post027_restore as runner


def environment(unit, folder):
    return jobs.unit_environment(folder, jobs.owner(unit))


@pytest.mark.parametrize('concurrency', [1, 3])
def test_real_processes_isolated_bounded_and_replayed_in_fact_order(tmp_path, monkeypatch, capsys, concurrency):
    assert jobs.CONCURRENCY == 3
    monkeypatch.setattr(jobs, 'CONCURRENCY', concurrency)
    units = jobs.ERAS + jobs.RELEASES + (jobs.PREVIOUS,)
    assert len(set(map(jobs.target_database, units))) == len(set(map(jobs.owner, units))) == len(units) == 14
    assert jobs.target_database(None) == jobs.target_database('released056')
    facts = [line.replace(r'\.', '.').replace('(?:jobs|printers|jobs-printers)', 'jobs')
             for line in support.expected_facts('native')]
    chunks = [[facts[2]], [facts[3]], facts[4:7], *[[line] for line in facts[7:16]], facts[16:20], [facts[-2]]]
    by_unit = dict(zip(units, chunks, strict=True))
    def setup(unit, folder):
        return dict(environment(unit, folder), FACTS='\n'.join(by_unit[unit]), LIMIT=str(concurrency))

    script = """
import os, sys, tempfile, time
from pathlib import Path
unit = sys.argv[1]
root = Path.cwd()
assert Path(tempfile.gettempdir()).resolve() == root == Path(os.environ['ODIN_DATA_DIR']).resolve()
assert root.name == unit and 'DATABASE_PASSWORD_FILE' not in os.environ
assert os.environ['POST027_NATIVE_URL'] == 'post027_' + unit.replace('-', '_') + '_owner'
assert Path(os.environ['ODIN_AUDIT_KEY_DIR']).parent.resolve() == root
for name in ('credential', 'maintenance'):
    (root / name).touch(exist_ok=False)
(root / 'backups').mkdir()
print('start', unit, os.getpid(), time.monotonic())
(root / 'started').touch()
if unit.startswith('era') and os.environ['LIMIT'] == '3':
    while not all((root.parent / name / 'started').exists() for name in ('era25', 'era26', 'era27')):
        time.sleep(.01)
    if unit == 'era25':
        while not (root.parent / 'era26' / 'done').exists():
            time.sleep(.01)
time.sleep(.03)
print('detail', unit, file=sys.stderr)
print(os.environ['FACTS'])
print('end', unit, time.monotonic())
(root / 'done').touch()
"""
    print(*facts[:2], sep='\n')
    with jobs.run_units(tmp_path, units, [sys.executable, '-u', '-c', script], setup, timeout=20):
        print(*facts[20:-2], sep='\n')
    print(facts[-1])
    output = capsys.readouterr().out
    assert support.validate_facts(output, 'native') == facts
    events = [line.split() for line in output.splitlines() if line.startswith(('start ', 'detail ', 'end '))]
    assert [(e[0], e[1]) for e in events] == [(event, unit) for unit in units for event in ('start', 'detail', 'end')]
    assert len({e[2] for e in events if e[0] == 'start'}) == len(units)
    intervals = [(float(start[-1]), float(end[-1])) for start, end in zip(events[::3], events[2::3])]
    assert max(sum(begin <= tick < end for begin, end in intervals) for tick, _ in intervals) == concurrency
    if concurrency == 3:
        assert intervals[1][1] < intervals[0][1]


def test_failure_drains_queue_and_keeps_one_redacted_proof_log(tmp_path):
    script = """
from pathlib import Path
import sys
from ops.database_parity import restore_proof_units as jobs
def env(unit, folder):
    return jobs.unit_environment(folder, unit)
worker = '''import sys, time
unit = sys.argv[1]
print("restore-substep [0.100s]", unit)
if unit == "bad":
    print("JWT_SECRET_KEY=synthetic-regression-value", file=sys.stderr)
    sys.exit(7)
time.sleep(.1)
print("finished", unit)'''
with jobs.run_units(Path(sys.argv[1]), ('slow', 'bad', 'sibling', 'queued', jobs.PREVIOUS),
                    [sys.executable, '-u', '-c', worker], env, timeout=10):
    print('unexpected success')
"""
    log = tmp_path / 'proof.log'
    code, output = runner.run_proof_steps([sys.executable, '-c', script, str(tmp_path)], 'native',
                                          time.monotonic(), log, timeout=15)
    assert code != 0 and 'unexpected success' not in output
    evidence = log.read_text()
    assert 'bad exited with 7' in evidence
    assert 'synthetic-regression-value' not in evidence and '[REDACTED]' in evidence
    assert evidence.count('restore-substep') == 5
    assert [line for line in evidence.splitlines() if line.startswith('finished ')] == [
        'finished slow', 'finished sibling', 'finished queued', 'finished previous-release']


def test_hang_reaps_worker_and_descendant_and_keeps_partial_output(tmp_path, capsys):
    script = """
import os, signal, subprocess, sys, time
if sys.argv[1] == 'stuck':
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
    print('partial', os.getpid(), child.pid, flush=True)
    time.sleep(30)
else:
    print('finished', sys.argv[1])
"""
    with pytest.raises(TimeoutError, match='stuck'):
        with jobs.run_units(tmp_path, ('stuck', 'other', jobs.PREVIOUS),
                            [sys.executable, '-u', '-c', script], environment, timeout=1):
            pytest.fail('hung worker admitted')
    output = capsys.readouterr().out
    first, second = output.splitlines()[:2]
    assert second == 'finished other' and output.endswith('finished previous-release\n')
    assert 'stuck exited with -9' in output
    _, worker, child = first.split()
    with pytest.raises(ChildProcessError):
        os.waitpid(int(worker), os.WNOHANG)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        # A reaped descendant needs no process listing (some test hosts restrict ps).
        try:
            os.kill(int(child), 0)
        except ProcessLookupError:
            break
        # A container's first process may not reap orphans: a stopped child can stay listed as a zombie.
        state = subprocess.run(['ps', '-o', 'stat=', '-p', child], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith('Z'):
            break
        time.sleep(.02)
    else:
        pytest.fail('worker descendant survived')


def test_sweep_and_closed_child_temp_are_private(tmp_path, monkeypatch):
    from modules.system import restore_artifacts as artifacts
    one, two = tmp_path / 'one', tmp_path / 'two'
    first, second = ('odin_validate_' + letter * 20 for letter in 'ab')
    work = 'preserved056-child-abcdefgh'
    for root, database in ((one, first), (two, second)):
        (root / 'backups').mkdir(parents=True)
        (root / work).mkdir()
        artifacts.record(root / 'backups', database)
    monkeypatch.setattr(artifacts, '_POSIX_TEMP_DIRS', (two,))
    monkeypatch.setattr(artifacts, '_preserved_temp_policy', lambda: (1, {'preserved056-child'}))
    with jobs.isolated_worker(one):
        child_temp = subprocess.check_output([sys.executable, '-I', '-c',
                                              'import tempfile; print(tempfile.gettempdir())'],
                                             env={}, text=True)
        assert Path(child_temp.strip()) == one
        assert list(artifacts._preserved_temp_roots()) == [one]
        swept = artifacts.sweep_stale(one / 'backups', None, None, now=time.time() + 86400, drop=list)
    assert swept == {'databases': [first], 'files': [work]}
    assert (two / work).is_dir()
    assert set(artifacts.journal_entries(two / 'backups')) == {second}


def test_validation_scan_scopes_by_creator_and_final_scan_finds_unjournaled_names():
    from sqlalchemy import create_engine
    admin = create_engine('sqlite://')
    first, second, unowned = ('odin_validate_' + letter * 20 for letter in 'abc')
    with admin.begin() as c:
        c.exec_driver_sql('CREATE TABLE pg_roles(oid INTEGER, rolname TEXT)')
        c.exec_driver_sql('CREATE TABLE pg_database(datdba INTEGER, datname TEXT)')
        c.exec_driver_sql('INSERT INTO pg_roles VALUES (?, ?)', [(1, jobs.owner('era25')), (2, jobs.owner('era26'))])
        c.exec_driver_sql('INSERT INTO pg_database VALUES (?, ?)', [
            (1, first), (1, 'post027_target_era25'), (2, second), (3, unowned)])
    assert jobs.validation_databases(admin, 'era25') == {first}
    assert jobs.validation_databases(admin, 'era26') == {second}
    assert jobs.validation_databases(admin, 'era27') == set()
    assert jobs.validation_databases(admin) == {first, second, unowned}
    admin.dispose()


def test_hang_after_workers_still_replays_previous_release(tmp_path, capsys):
    with pytest.raises(TimeoutError, match='sequential checks'):
        with jobs.run_units(tmp_path, (jobs.PREVIOUS,), [sys.executable, '-c', "print('baseline')"],
                            environment, timeout=1):
            print('sequential')
            time.sleep(30)
    assert capsys.readouterr().out.splitlines() == ['sequential', 'baseline']


def test_timeout_unwinds_the_real_validator_supervisor(tmp_path, capsys):
    # Use the actual separate-session launch and reap path with a sleeping
    # interpreter in place of the frozen database validator.
    script = """
from pathlib import Path
import os, subprocess, sys, time
from unittest.mock import patch
from core.schema import preserved029
from ops.database_parity.restore_proof_units import isolated_worker
with isolated_worker(Path.cwd()):
    launch = subprocess.Popen
    def hung_validator(argv, **kwargs):
        assert kwargs['start_new_session']
        child = launch([*argv[:2], '-c', 'import time; time.sleep(30)'], **kwargs)
        print('validator', child.pid, flush=True)
        return child
    with patch.object(subprocess, 'Popen', hung_validator):
        preserved029._bounded_child(Path.cwd() / 'unused', time.monotonic() + 30)
"""
    root = Path(__file__).resolve().parents[2]
    def setup(unit, folder):
        return dict(environment(unit, folder), PYTHONPATH=os.pathsep.join(map(str, (root, root / 'backend'))))

    with pytest.raises(TimeoutError, match='era25'):
        with jobs.run_units(tmp_path, ('era25',), [sys.executable, '-u', '-c', script], setup, timeout=3):
            pytest.fail('validator hang admitted')
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith('validator ')
    with pytest.raises(ProcessLookupError):
        os.kill(int(first.split()[1]), 0)
