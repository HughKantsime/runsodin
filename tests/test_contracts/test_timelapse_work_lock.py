"""B256: real flock, publication journal and transport, with a synthetic codec."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import logging
import os
import subprocess
import sys
from threading import Event
import time

import pytest
from sqlalchemy import select, text

from core import timelapse_media_worker
from core.media_process_capability import complete_media_transport, prepare
from core.sender_process_group import GroupCompletion, GroupLaunch, GroupRetirement
from core.timelapse_manifest import _root
from core.timelapse_media_errors import RetirementUnavailable
from core.timelapse_media_lock import (
    MediaGuardBusy, MediaGuardUnavailable, acquire_media_guard, acquire_work_guard, enter_work,
)
from core.timelapse_publication_recovery import publications
from core.timelapse_recipes import make_recipe
from modules.archives import timelapse_encode, timelapse_recovery
from modules.archives.timelapse_frame_publication import FrameJournal
from modules.archives.timelapse_snapshot_graph import fence_graph_scope
from tests.test_contracts.test_timelapse_edit_publication import edit, run
from tests.test_contracts.test_timelapse_encoder_publication import encode
from tests.test_contracts.test_timelapse_route_activation import (
    activated, encoder, frame_writer, owned_runtime, prepared_source, review_db,
)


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

        def wait_worker(self, deadline):
            assert timelapse_media_worker.read_message(self.reader, deadline, 65536) == self.manifest
            during_run(self.copies[0], deadline)
            return GroupCompletion(True, 'synthetic')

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
    monkeypatch.setattr(timelapse_recovery, '_skipped_sweeps', 0)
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
            timelapse_recovery.recover_publications(writer.SessionLocal, root)
            assert timelapse_recovery._skipped_sweeps == 1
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
    times = [r.args for r in caplog.records if r.msg.startswith('Timelapse encode seconds')]
    assert len(times) == 1 and len(times[0]) == 4 and all(t >= 0 for t in times[0])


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
    monkeypatch.setattr(timelapse_recovery, '_skipped_sweeps', 0)
    try:
        assert not encode(encoder)
        assert child is not None
        before = state(writer, tid)
        assert before[0]['phase'] == 'worker_admitted'
        with acquire_media_guard(root, tid), pytest.raises(MediaGuardBusy):
            acquire_work_guard(root, tid)
        timelapse_recovery.recover_publications(writer.SessionLocal, root)
        assert timelapse_recovery._skipped_sweeps == 1 and state(writer, tid) == before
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
                publications.c.kind == kind)).one()

    monkeypatch.setattr(service.EditJournal, 'work', stop)
    monkeypatch.setattr(timelapse_recovery, '_skipped_sweeps', 0)
    with pytest.raises(InterruptedError):
        run(edit, recipe=recipe)
    with enter_work(root, tid):
        for attempt in range(1, 5):
            timelapse_recovery.recover_publications(writer.SessionLocal, root)
            assert status() == ('admitted', 'active')
            assert timelapse_recovery._skipped_sweeps == attempt
            assert sum('skipped' in m for m in caplog.messages) == int(attempt >= 3)
    assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
    assert timelapse_recovery._skipped_sweeps == 0 and status() == ('admitted', 'abandoned')


def test_folder_reacquisition_deadline_preserves_admission(encoder, monkeypatch):
    writer, tid, root, *_ = encoder
    work = timelapse_encode.EncodeJournal.work
    held = []

    def short_run(journal, identifier):
        journal.deadline = time.monotonic() + .5
        return work(journal, identifier)

    def contend(fd, deadline):
        held.append((acquire_media_guard(root, tid), deadline))

    monkeypatch.setattr(timelapse_encode.EncodeJournal, 'work', short_run)
    synthetic_worker(monkeypatch, root, contend)
    try:
        assert not encode(encoder)
        assert held and time.monotonic() >= held[0][1]
        op, row = state(writer, tid)
        assert (op['phase'], op['state'], row['status']) == ('worker_admitted', 'active', 'encoding')
        with acquire_work_guard(root, tid):
            pass
    finally:
        for guard, _ in held:
            guard.close()
    with enter_work(root, tid), acquire_media_guard(root, tid):
        pass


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
