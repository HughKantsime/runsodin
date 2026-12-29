"""B256: real flock, publication journal and transport, with a synthetic codec."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import logging
import os
import re
import subprocess
import sys
from threading import Event, Timer
import time

import pytest
from sqlalchemy import select, text

from core import timelapse_media_lock, timelapse_media_worker
from core.media_process_capability import complete_media_transport, prepare
from core.sender_process_group import GroupCompletion, GroupLaunch, GroupRetirement
from core.timelapse_manifest import _root
from core.timelapse_media_errors import RetirementUnavailable
from core.timelapse_media_lock import (
    MediaGuardBusy, MediaGuardUnavailable, acquire_media_guard, acquire_work_guard, enter_work,
)
from core.timelapse_publication_recovery import publications
from core.timelapse_recipes import make_recipe
from modules.archives import timelapse_encode, timelapse_recovery, timelapse_refusals
from modules.archives.timelapse_frame_publication import FrameJournal
from modules.archives.timelapse_snapshot_graph import fence_graph_scope
from tests.test_contracts.test_timelapse_edit_publication import edit, run
from tests.test_contracts.test_timelapse_encoder_publication import encode
from tests.test_contracts.test_timelapse_route_activation import (
    activated, encoder, frame_writer, owned_runtime, prepared_source, review_db,
)


@pytest.fixture(autouse=True)
def fresh_diagnostics(monkeypatch):
    monkeypatch.setattr(timelapse_refusals, '_recent', OrderedDict())
    monkeypatch.setattr(timelapse_recovery, '_skipped_sweeps', 0)
    monkeypatch.setattr(timelapse_recovery, '_skipped_work_sweeps', 0)


def timing(caplog, *, resumed):
    line, = [m for m in caplog.messages if m.startswith('Timelapse encode seconds')]
    fields = 'wait post removal' if resumed else 'plan codec wait post removal'
    pattern = ''.join(rf' {key}=[0-9]+\.[0-9]{{3}}' for key in fields.split())
    pattern += r' frames=[0-9]+ limit=[0-9]+\.[0-9]'
    assert re.fullmatch(f'Timelapse encode seconds resumed={int(resumed)}' + pattern, line)
    return float(line.split(' wait=')[1].split()[0])


def state(writer, tid):
    with writer.SessionLocal() as db:
        op = db.execute(select(publications).where(
            publications.c.kind == 'encode', publications.c.source_timelapse_id == tid)).mappings().one()
        row = db.execute(text('SELECT * FROM timelapses WHERE id=:id'), {'id': tid}).mappings().one()
        return dict(op), dict(row)


def synthetic_worker(monkeypatch, root, during_run):
    # Exercise the production arm/wait boundary, including parent verification.
    class Group:
        def __init__(self, argv, *, media, channels, defer_start):
            assert defer_start and media.guard.name == 'work.lock'
            self._media_capability = media
            _, self.copies, _ = prepare(media, argv)
            self.reader = os.dup(channels['input'])
            self.result = os.dup(channels['result'])

        def arm(self):
            with acquire_media_guard(root, 1):
                pass
            out = self.copies[2]
            os.write(out, b'synthetic video')
            result = dict(self.manifest)
            result['frame_count'] = len(result.pop('frames'))
            result['output'] = timelapse_media_worker.file_facts(out)
            os.write(self.result, (json.dumps(result) + '\n').encode())
            return GroupLaunch(True, True, 'synthetic')

        def wait_worker(self, deadline, *, max_wait_seconds):
            assert max_wait_seconds == 14400
            assert timelapse_media_worker.read_message(self.reader, deadline, 65536) == self.manifest
            completion = during_run(self.copies[0], deadline)
            return completion if completion is not None else GroupCompletion(True, 'synthetic')

        def retire(self):
            if self.copies:
                for fd in (*self.copies, self.reader, self.result):
                    os.close(fd)
                self.copies = ()
            return GroupRetirement(True, 'synthetic', channels_closed=True)

    def transport(group, manifest, **kwargs):
        group.manifest = manifest
        return complete_media_transport(group, manifest, **kwargs)

    monkeypatch.setattr(timelapse_encode, 'OwnedSenderGroup', Group)
    monkeypatch.setattr(timelapse_encode, 'complete_media_transport', transport)


def ticket(writer, db, pid, jid):
    db.execute(text("INSERT INTO printers(id,name,org_id,shared,timelapse_enabled,is_active) "
                    "VALUES(:pid,:name,1,FALSE,TRUE,TRUE)"), dict(pid=pid, name=f'Printer {pid}'))
    db.execute(text("INSERT INTO jobs(id,item_name,printer_id,print_file_id,charged_to_org_id,status) "
                    "VALUES(:jid,'Print',:pid,111,1,'printing')"), dict(pid=pid, jid=jid))
    return writer.get_or_create_timelapse(db, pid, jid, return_ticket=True)


def test_concurrent_capture_read_recovery_and_reentry(activated, frame_writer, review_db, monkeypatch, caplog):
    client, engine, root, ready, version, auth = activated
    writer = frame_writer[0]
    a = ticket(writer, review_db, 78, 445)
    b = ticket(writer, review_db, 79, 446)
    for _ in range(2):
        assert writer.capture_frame(78, a.timelapse_id, nonce=a.nonce, job_id=445)
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=445"))
    review_db.commit()
    entered, release = Event(), Event()
    checked = []
    read_frame = timelapse_media_worker.read_frame

    def verify(*args):
        with pytest.raises(MediaGuardBusy):
            acquire_media_guard(root, ready)
        checked.append(True)
        return read_frame(*args)

    def wait(fd, deadline):
        entered.set()
        assert release.wait(10)

    def finish():
        return writer.encode_timelapse(a.timelapse_id, printer_id=78, nonce=a.nonce, job_id=445)

    synthetic_worker(monkeypatch, root, wait)
    monkeypatch.setattr(timelapse_media_worker, 'read_frame', verify)
    caplog.set_level(logging.INFO, logger='odin.timelapse')
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(finish)
        try:
            assert entered.wait(5)
            with acquire_media_guard(root, ready) as folder:
                folder.assert_owned()
            before = state(writer, a.timelapse_id)
            assert (before[0]['phase'], before[0]['state'], before[1]['status']) == (
                'worker_admitted', 'active', 'encoding')
            assert writer.capture_frame(79, b.timelapse_id, nonce=b.nonce, job_id=446)
            headers = {'Authorization': 'Bearer ' + auth, 'If-Match': f'"{version}"'}
            path = f'/timelapses/{ready}'
            for endpoint in ('stream', 'download'):
                response = client.get(path + '/' + endpoint, headers=headers)
                assert response.status_code == 200
                assert response.content == next(root.glob('encode_*.mp4')).read_bytes()
            assert finish() is False
            identifier = 'a' * 32
            for response in (
                client.post(path + '/trim', headers=headers, json={'operation_id': identifier, 'end_seconds': .09}),
                client.get(path + '/edits/' + identifier, headers=headers),
            ):
                assert response.status_code == 503 and response.headers['Retry-After'] == '1'
                assert response.json()['error']['retriable'] is True
            with monkeypatch.context() as patch:
                patch.setattr(FrameJournal, 'write', lambda *args: False)
                assert not writer.capture_frame(79, b.timelapse_id, nonce=b.nonce, job_id=446)
            with engine.connect() as db:
                frames = select(publications.c.state).where(publications.c.source_nonce == b.nonce).order_by(
                    publications.c.frame_number)
                assert db.scalars(frames).all() == ['complete', 'active']
            for attempt in range(1, 4):
                assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
                assert timelapse_recovery._skipped_sweeps == 0
                assert timelapse_recovery._skipped_work_sweeps == attempt
                warnings = [m for m in caplog.messages if m.startswith('Timelapse recovery')]
                assert warnings == (['Timelapse recovery left operations alone for 3 checks in a row because a recording '
                                     'was still being finished or edited'] if attempt == 3 else [])
            with engine.connect() as db:
                assert db.scalars(frames).all() == ['complete', 'abandoned']
            assert state(writer, a.timelapse_id) == before
            assert not any('encode refused' in m or 'skipped' in m for m in caplog.messages)
            assert not result.done()
        finally:
            release.set()
        assert result.result() is True
    assert checked == [True, True]
    assert state(writer, a.timelapse_id)[1]['status'] == 'ready'
    timing(caplog, resumed=False)


def test_surviving_worker_excludes_recovery(encoder, monkeypatch):
    writer, tid, root, *_ = encoder
    child = None

    def interrupt(fd, deadline):
        nonlocal child
        child = subprocess.Popen([sys.executable, '-c',
            'import os,sys; os.fstat(int(sys.argv[1])); sys.stdin.buffer.read(1)', str(fd)],
            pass_fds=(fd,), stdin=subprocess.PIPE)
        raise ValueError('Parent interrupted')

    synthetic_worker(monkeypatch, root, interrupt)
    try:
        assert not encode(encoder)
        assert child is not None
        before = state(writer, tid)
        assert before[0]['phase'] == 'worker_admitted'
        with acquire_media_guard(root, tid), pytest.raises(MediaGuardBusy):
            acquire_work_guard(root, tid)
        timelapse_recovery.recover_publications(writer.SessionLocal, root)
        assert timelapse_recovery._skipped_work_sweeps == 1 and state(writer, tid) == before
    finally:
        if child is not None:
            child.communicate(b'x', timeout=5)
    assert child.returncode == 0
    assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
    assert state(writer, tid)[0]['state'] == 'abandoned'


@pytest.mark.parametrize('kind', ['trim', 'speed'])
def test_recovery_skips_edit_until_work_released(edit, frame_writer, monkeypatch, caplog, kind):
    service, engine, root, tid, *_ = edit
    writer = frame_writer[0]
    recipe = make_recipe('trim', start_seconds=0, end_seconds=.09) if kind == 'trim' else make_recipe('speed', multiplier=2)

    def stop(*args):
        with pytest.raises(MediaGuardBusy):
            acquire_work_guard(root, tid)
        with pytest.raises(MediaGuardBusy):
            acquire_media_guard(root, tid)
        raise InterruptedError()

    def status():
        with engine.connect() as db:
            return db.execute(select(publications.c.phase, publications.c.state).where(
                publications.c.kind == kind)).all()

    monkeypatch.setattr(service.EditJournal, 'work', stop)
    # B256: two interrupted operations skipped together still count as one sweep.
    for identifier in ('a' * 32, 'b' * 32):
        with pytest.raises(InterruptedError):
            run(edit, identifier, recipe=recipe)
    with enter_work(root, tid):
        for attempt in range(1, 5):
            timelapse_recovery.recover_publications(writer.SessionLocal, root)
            assert status() == [('admitted', 'active')] * 2
            assert timelapse_recovery._skipped_work_sweeps == attempt
            assert sum('operations alone' in m for m in caplog.messages) == int(attempt >= 3)
            assert not any('media lock was busy' in m for m in caplog.messages)
    assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
    assert timelapse_recovery._skipped_sweeps == timelapse_recovery._skipped_work_sweeps == 0
    assert status() == [('admitted', 'abandoned')] * 2


def test_busy_work_is_quiet(encoder, caplog):
    _, tid, root, *_ = encoder
    with acquire_work_guard(root, tid):
        assert encode(encoder) is False
    assert not caplog.messages


@pytest.mark.parametrize('upgrade', [False, True])
def test_first_folder_timeout_warns(encoder, caplog, upgrade, monkeypatch):
    _, tid, root, *_ = encoder
    if upgrade:
        (root / '.locks/work.lock').unlink()

    # Keep real flock contention, but advance only the lock's clock on each retry.
    class Clock:
        elapsed = 0.0

        def monotonic(self):
            return self.elapsed

        def sleep(self, seconds):
            self.elapsed += seconds

    clock = Clock()
    monkeypatch.setattr(timelapse_media_lock, 'time', clock)
    with acquire_media_guard(root, tid, create=False):
        assert encode(encoder) is False
        assert 10 <= clock.elapsed < 10.2  # the full ten second timeout, whatever the retry step
    assert caplog.messages == [f'Timelapse {tid} encode refused: media_guard_unavailable']


def test_upgrade_waits_to_create_work_lock(encoder):
    writer, tid, root, *_ = encoder
    path = root / '.locks/work.lock'
    path.unlink()
    held = Event()

    def hold():
        with acquire_media_guard(root, tid, create=False) as guard:
            held.set()
            time.sleep(1)
            assert not path.exists()
            guard.assert_owned()

    with ThreadPoolExecutor(max_workers=1) as pool:
        holder = pool.submit(hold)
        assert held.wait(5)
        assert encode(encoder)
        holder.result()
    assert path.exists() and state(writer, tid)[1]['status'] == 'ready'


@pytest.fixture
def short_deadline(monkeypatch):
    work = timelapse_encode.EncodeJournal.work
    journals = []

    def short_run(journal, identifier):
        journals.append(journal)
        journal.deadline = time.monotonic() + .5
        return work(journal, identifier)

    monkeypatch.setattr(timelapse_encode.EncodeJournal, 'work', short_run)
    return journals


@pytest.mark.parametrize('outcome, reason', [
    ('early_error', 'worker_result_unconfirmed'),
    ('deadline_error', 'worker_result_unconfirmed'),
    ('abnormal_exit', 'worker_result_unconfirmed'),
    ('late_success', 'media_guard_lost_after_run'),
])
def test_worker_error_or_expired_deadline(encoder, short_deadline, monkeypatch, caplog, outcome, reason):
    writer, tid, root, *_ = encoder
    closed = []

    def finish(fd, deadline):
        closed.append(short_deadline[0].guard)
        if outcome == 'early_error':
            raise ValueError('Media result absent')
        time.sleep(max(0, deadline - time.monotonic()))
        if outcome == 'deadline_error':
            raise ValueError('Media transport deadline')
        if outcome == 'abnormal_exit':
            return GroupCompletion(False, 'abnormal exit')

    synthetic_worker(monkeypatch, root, finish)
    if outcome == 'abnormal_exit':
        transport = timelapse_encode.complete_media_transport

        def check_error(*args, **kwargs):
            with pytest.raises(ValueError, match='Media completion unconfirmed') as caught:
                transport(*args, **kwargs)
            raise caught.value

        monkeypatch.setattr(timelapse_encode, 'complete_media_transport', check_error)
    assert encode(encoder) is False
    assert caplog.messages == [f'Timelapse {tid} encode refused: {reason}']
    assert short_deadline[0].codec_seconds > 0 and short_deadline[0].guard is closed[0]
    with pytest.raises(MediaGuardUnavailable):
        closed[0].assert_owned()
    assert state(writer, tid)[0]['phase'] == 'worker_admitted'


def test_folder_reacquisition_deadline_preserves_admission(encoder, short_deadline, monkeypatch, caplog):
    writer, tid, root, *_ = encoder
    held = []

    def contend(fd, deadline):
        held.append((acquire_media_guard(root, tid), deadline))

    synthetic_worker(monkeypatch, root, contend)
    try:
        assert not encode(encoder)
        assert held and time.monotonic() >= held[0][1]
        assert caplog.messages == [f'Timelapse {tid} encode refused: media_guard_lost_after_run']
        op, row = state(writer, tid)
        assert (op['phase'], op['state'], row['status']) == ('worker_admitted', 'active', 'encoding')
        with acquire_work_guard(root, tid):
            pass
    finally:
        for guard, _ in held:
            guard.close()
    with enter_work(root, tid), acquire_media_guard(root, tid):
        pass


def test_finished_worker_waits_for_folder(encoder, monkeypatch, caplog):
    writer, tid, root, *_ = encoder
    timers = []

    def contend(fd, deadline):
        guard = acquire_media_guard(root, tid)
        timer = Timer(2, guard.close)
        timers.append(timer)
        timer.start()

    synthetic_worker(monkeypatch, root, contend)
    caplog.set_level(logging.INFO, logger='odin.timelapse')
    try:
        assert encode(encoder)
    finally:
        for timer in timers:
            timer.join()
    assert state(writer, tid)[1]['status'] == 'ready'
    assert timing(caplog, resumed=False) >= 1.9


@pytest.mark.parametrize('recovery', [False, True])
def test_resumed_timing_omits_codec_and_plan(encoder, monkeypatch, caplog, recovery):
    writer, tid, root, *_ = encoder
    with monkeypatch.context() as patch:
        patch.setattr(timelapse_encode.EncodeJournal, 'resume', lambda *args: False)
        assert not encode(encoder)
    assert state(writer, tid)[0]['phase'] == 'output_ready'
    caplog.set_level(logging.INFO, logger='odin.timelapse')
    if recovery:
        assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
    else:
        assert encode(encoder)
    assert state(writer, tid)[1]['status'] == 'ready'
    timing(caplog, resumed=True)


def test_upgrade_never_creates_work_under_a_live_folder_guard(tmp_path):
    locks = tmp_path / '.locks'
    locks.mkdir(mode=0o700)
    (locks / 'media.lock').touch(mode=0o600)
    path = locks / 'work.lock'
    with acquire_media_guard(tmp_path, 1, create=False) as guard:
        assert fcntl.fcntl(guard.fileno(), fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
        with pytest.raises(MediaGuardUnavailable):
            acquire_media_guard(tmp_path, 1, name='work.lock')
        code = """
from core.timelapse_media_lock import enter_work, MediaGuardBusy
import sys
try:
    enter_work(sys.argv[1], 2)
except MediaGuardBusy:
    sys.exit(0)
sys.exit(1)
"""
        subprocess.run([sys.executable, '-c', code, str(tmp_path)], cwd='backend', check=True, timeout=5)
        assert not path.exists()
        guard.assert_owned()
    with enter_work(tmp_path, 2) as work, acquire_media_guard(tmp_path, 1) as folder:
        assert fcntl.fcntl(work.fileno(), fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDWR
        assert path.stat().st_size == 0 and path.stat().st_ino == os.fstat(work.fileno()).st_ino
        folder.assert_owned()
        work.assert_owned()


@pytest.mark.parametrize('unsafe', ['symlink', 'nonempty', 'mode', 'linked'])
def test_invalid_work_file_refuses_both_guards(tmp_path, unsafe):
    with acquire_media_guard(tmp_path, 1):
        pass
    path = tmp_path / '.locks/work.lock'
    if unsafe == 'symlink':
        path.rename(tmp_path / 'target')
        path.symlink_to(tmp_path / 'target')
    elif unsafe == 'nonempty':
        path.write_bytes(b'x')
    elif unsafe == 'mode':
        path.chmod(0o644)
    else:
        os.link(path, tmp_path / 'link')
    for acquire in (enter_work, acquire_media_guard):
        with pytest.raises(MediaGuardUnavailable):
            acquire(tmp_path, 1)


def test_work_guard_has_no_folder_authority(tmp_path, review_db):
    with pytest.raises(MediaGuardUnavailable):
        acquire_media_guard(tmp_path, 1, name='other.lock')
    assert not (tmp_path / '.locks').exists()
    with enter_work(tmp_path, 1) as work, _root(tmp_path) as (_, identity):
        with pytest.raises(MediaGuardUnavailable):
            work.locks_inode()
        with pytest.raises(RetirementUnavailable):
            fence_graph_scope(review_db, work, identity)
        work.assert_owned()
        (tmp_path / '.locks/work.lock').rename(tmp_path / 'old')
        (tmp_path / '.locks/work.lock').touch(mode=0o600)
        with pytest.raises(MediaGuardUnavailable):
            work.assert_owned()


@pytest.mark.parametrize('acquire', [acquire_media_guard, enter_work])
def test_failed_guard_entry_releases_flock(tmp_path, acquire):
    guard = acquire(tmp_path, 1)
    path = tmp_path / '.locks' / guard.name
    path.chmod(0o644)
    with pytest.raises(MediaGuardUnavailable), guard:
        pytest.fail('Changed lock was accepted')
    path.chmod(0o600)
    with acquire(tmp_path, 1):
        pass


@pytest.mark.parametrize('elapsed, reason, limit', [
    (292, 'worker_result_unconfirmed', 291),
    (302, 'worker_result_unconfirmed', 301),
    (302, 'media_guard_lost_after_run', 301),
])
def test_encode_timeout_diagnostic(encoder, monkeypatch, caplog, elapsed, reason, limit):
    from types import SimpleNamespace
    _, tid, root, *_ = encoder
    now = time.monotonic()

    def finish(fd, deadline):
        nonlocal now
        now += elapsed
        if reason == 'worker_result_unconfirmed':
            raise ValueError('Media result absent')

    monkeypatch.setattr(timelapse_encode, 'time', SimpleNamespace(monotonic=lambda: now))
    synthetic_worker(monkeypatch, root, finish)
    caplog.set_level(logging.INFO, logger='odin.timelapse')
    assert not encode(encoder)
    assert caplog.messages == [
        f'Timelapse {tid} encode stopped at its time limit frames=3 limit={limit}',
        f'Timelapse {tid} encode refused: {reason}',
    ]
