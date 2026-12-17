"""Process supervision inside the disposable native proof container."""
from contextlib import contextmanager
import os
import signal
import subprocess
import tempfile
import time
from unittest.mock import patch


CONCURRENCY = 3
ERAS = ('era25', 'era26', 'era27')
RELEASES = ('released060', 'released062', 'released065', 'released066', 'released086', 'released090',
            'released057', 'released056')
POWER = ('power95', 'power96', 'power97', 'power98', 'power99')
PREVIOUS = 'previous-release'


def owner(unit):
    return 'post027_' + unit.replace('-', '_') + '_owner'


def target_database(unit):
    # The sequential round trip continues on the actual 056 restore.
    if unit in (None, 'released056'):
        return 'post027_target'
    if unit == PREVIOUS:
        return 'post027_baseline_target'
    return 'post027_target_' + unit


def validation_databases(admin, unit=None):
    """PostgreSQL retains the creator even after a validator forgets its journal."""
    from sqlalchemy import text
    sql = "SELECT datname FROM pg_database WHERE datname LIKE 'odin_validate_%'"
    params = {}
    if unit is not None:
        sql += " AND datdba = (SELECT oid FROM pg_roles WHERE rolname=:owner)"
        params['owner'] = owner(unit)
    with admin.connect() as connection:
        return frozenset(connection.execute(text(sql), params).scalars())


def unit_environment(folder, url):
    env = os.environ.copy()
    for key in ('DATABASE_PASSWORD_FILE', 'DATABASE_URL', 'JWT_SECRET_KEY', 'PYTHONPYCACHEPREFIX'):
        env.pop(key, None)
    return dict(env, POST027_NATIVE_URL=url, ODIN_DATA_DIR=str(folder), TMPDIR=str(folder),
                ODIN_AUDIT_KEY_DIR=str(folder / 'audit'), LICENSE_DIR=str(folder),
                TMP=str(folder), TEMP=str(folder), PYTHONDONTWRITEBYTECODE='1')


@contextmanager
def isolated_worker(folder):
    """Keep even old validators with a closed environment inside this unit."""
    from modules.system import restore_artifacts

    class WorkerProcess(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            if kwargs.get('env') is not None:
                kwargs['env'] = {'TMPDIR': str(folder), **kwargs['env']}
            super().__init__(*args, **kwargs)

    def stop(signum, frame):
        # Unwind _bounded_child, which owns the validator's separate session.
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, stop)
    try:
        with patch.object(tempfile, 'tempdir', str(folder)), \
                patch.object(restore_artifacts, '_POSIX_TEMP_DIRS', ()), \
                patch.object(subprocess, 'Popen', WorkerProcess):
            yield
    finally:
        signal.signal(signal.SIGTERM, previous)


@contextmanager
def run_units(root, units, command, environment, *, timeout, finished=None, sample=None):
    """Drain every job, even on failure. Replay the baseline after the serial checks."""
    deadline = time.monotonic() + timeout
    active = {}
    logs = {}
    failures = []
    pending = iter(units)
    ordered = [unit for unit in units if unit != PREVIOUS]
    next_sample = 0

    def replay(unit):
        path = logs.get(unit)
        if path:
            output = path.read_text(encoding='utf-8', errors='replace')
            print(output, end='' if output.endswith('\n') else '\n', flush=True)

    def timed_out(signum, frame):
        raise TimeoutError('Restore proof timed out during ' + (', '.join(active) or 'sequential checks'))

    # The native supervisor is a separate process from the host alarm. This
    # also covers a blocked database probe or a hang before baseline replay.
    previous = signal.signal(signal.SIGALRM, timed_out)
    try:
        signal.setitimer(signal.ITIMER_REAL, max(.001, timeout))
        try:
            while True:
                if time.monotonic() >= deadline:
                    timed_out(None, None)
                while len(active) < CONCURRENCY:
                    unit = next(pending, None)
                    if unit is None:
                        break
                    folder = root / unit
                    folder.mkdir(mode=0o700)
                    logs[unit] = folder / 'output.log'
                    with logs[unit].open('xb') as log:
                        try:
                            active[unit] = subprocess.Popen(
                                [*command, unit], cwd=folder, env=environment(unit, folder),
                                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                        except TimeoutError:
                            raise
                        except OSError as error:
                            failures.append(f'{unit} could not start ({type(error).__name__})')
                if not active:
                    break
                if sample and time.monotonic() >= next_sample:
                    sample()
                    next_sample = time.monotonic() + 1
                for unit, process in list(active.items()):
                    code = process.poll()
                    if code is not None:
                        del active[unit]
                        if code:
                            failures.append(f'{unit} exited with {code}')
                        if finished:
                            try:
                                finished(unit)
                            except TimeoutError:
                                raise
                            except Exception as error:
                                failures.append(f'{unit} cleanup failed ({type(error).__name__})')
                while ordered and ordered[0] in logs and ordered[0] not in active:
                    replay(ordered.pop(0))
                if active:
                    time.sleep(.05)
        finally:
            if active:
                signal.setitimer(signal.ITIMER_REAL, 0)
            # Give validator supervisors a chance to reap their separate sessions.
            for process in active.values():
                process.terminate()
            if active:
                time.sleep(.5)
            # Stop the entire group, including a blocked pg_dump or fixture writer.
            for process in active.values():
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    # macOS can return EPERM for a group whose leader has
                    # already finished unwinding the validator supervisor.
                    if process.poll() is None:
                        process.kill()
                        failures.append(f'Could not stop group {process.pid}')
            for unit, process in active.items():
                failures.append(f'{unit} exited with {process.wait()}')
            for unit in ordered:
                replay(unit)
            for failure in failures:
                print('Restore proof failed. ' + failure, flush=True)
        if failures:
            raise RuntimeError(', '.join(failures))
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        replay(PREVIOUS)
