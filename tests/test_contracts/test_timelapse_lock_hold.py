"""Real media guard contention with a synthetic camera and in-process HTTP reads."""
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event, Timer
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text

from core.app_errors import register_error_handlers
from core.timelapse_media_lock import (
    MediaGuardBusy, MediaGuardTimeout, MediaGuardUnavailable, acquire_media_guard,
)
from modules.archives import timelapse_frame_capture, timelapse_read_lease
from modules.archives.timelapse_frame_publication import FrameJournal
from tests.test_contracts.test_timelapse_route_activation import (
    activated, encoder, frame_writer, owned_runtime, prepared_source, review_db,
)


def capture(frame_writer):
    writer, tid, _, nonce = frame_writer
    return writer.capture_frame(77, tid, nonce=nonce, job_id=444)


def camera_hook(monkeypatch, writer, action):
    stream = writer.httpx.stream

    @contextmanager
    def camera(*args, **kwargs):
        with stream(*args, **kwargs) as response:
            action()
            yield response

    monkeypatch.setattr(writer.httpx, 'stream', camera)


@pytest.fixture
def recording(activated):
    client, _, root, tid, _, token = activated
    register_error_handlers(client.app)
    client.app.middleware_stack = None  # The fixture already started the app.

    def read(endpoint='stream'):
        return client.get(f'/timelapses/{tid}/{endpoint}', headers={'Authorization': 'Bearer ' + token})

    return read, root, tid


def test_other_recording_plays_during_camera_request(recording, frame_writer, review_db, monkeypatch):
    read, root, tid = recording
    writer = frame_writer[0]
    review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,print_file_id,charged_to_org_id,status) "
                           "VALUES(445,'Next print',77,111,1,'printing')"))
    ticket = writer.get_or_create_timelapse(review_db, 77, 445, return_ticket=True)
    assert ticket.timelapse_id != tid
    fetching, release = Event(), Event()

    def block():
        fetching.set()
        assert release.wait(8)

    camera_hook(monkeypatch, writer, block)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(writer.capture_frame, 77, ticket.timelapse_id, nonce=ticket.nonce, job_id=445)
        try:
            assert fetching.wait(5)
            response = read()
            assert response.status_code == 200
            assert response.content == next(root.glob('encode_*.mp4')).read_bytes()
            assert not result.done()
        finally:
            release.set()
        assert result.result() is True


def test_guard_is_free_inside_camera_request(frame_writer, monkeypatch):
    writer, tid, root, _ = frame_writer
    entered = []

    def probe():
        with acquire_media_guard(root, tid):
            entered.append(True)

    camera_hook(monkeypatch, writer, probe)
    assert capture(frame_writer) is True
    assert entered == [True]


@pytest.mark.parametrize('when', ['before', 'during'])
def test_camera_authority_required_on_both_sides(frame_writer, review_db, monkeypatch, when):
    writer, _, root, _ = frame_writer
    calls = []

    def disable():
        review_db.execute(text('UPDATE printers SET timelapse_enabled=FALSE WHERE id=77'))
        review_db.commit()

    def fetching():
        calls.append(True)
        disable()

    if when == 'before':
        disable()
    camera_hook(monkeypatch, writer, fetching)
    assert capture(frame_writer) is False
    assert calls == ([] if when == 'before' else [True])
    assert not list(root.rglob('*.jpg'))
    assert review_db.scalar(text('SELECT count(*) FROM timelapse_publications')) == 0


def test_job_ends_during_fetch(frame_writer, review_db, monkeypatch):
    writer, _, root, _ = frame_writer

    def finish():
        review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
        review_db.commit()

    camera_hook(monkeypatch, writer, finish)
    assert capture(frame_writer) is False
    assert review_db.scalar(text('SELECT status FROM jobs WHERE id=444')) == 'completed'
    assert not list(root.rglob('*.jpg'))
    assert review_db.scalar(text('SELECT count(*) FROM timelapse_publications')) == 0


def test_only_guarded_authority_locks_rows(frame_writer, review_db, monkeypatch):
    writer = frame_writer[0]
    engine = review_db.get_bind()
    before, guarded = [], []
    statements = before
    lock_graph = timelapse_frame_capture._lock_camera_graph

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.upper().strip())

    def guarded_graph(db, job_id):
        # This helper takes additional locks on PostgreSQL, but emits no SQL on SQLite.
        if statements is not guarded:
            pytest.fail('Camera graph locked before acquiring the media guard')
        lock_graph(db, job_id)

    def fetching():
        nonlocal statements
        statements = []

    def acquire(*args, **kwargs):
        nonlocal statements
        guard = acquire_media_guard(*args, **kwargs)
        statements = guarded
        return guard

    camera_hook(monkeypatch, writer, fetching)
    monkeypatch.setattr(timelapse_frame_capture, 'acquire_media_guard', acquire)
    monkeypatch.setattr(timelapse_frame_capture, '_lock_camera_graph', guarded_graph)
    event.listen(engine, 'before_cursor_execute', record)
    try:
        assert capture(frame_writer) is True
    finally:
        event.remove(engine, 'before_cursor_execute', record)
    assert before and not any(sql.startswith(('UPDATE ', 'LOCK TABLE ')) or 'FOR UPDATE' in sql for sql in before)
    for table in ('JOBS', 'PRINTERS', 'TIMELAPSES'):
        assert any(sql.startswith(f'SELECT ID FROM {table} WHERE') for sql in before)
        # Both namespace binding and the journal's authority callback must lock.
        assert sum(sql.startswith(f'UPDATE {table} SET ID=ID') or
                   (sql.startswith(f'SELECT ID FROM {table} WHERE') and 'FOR UPDATE' in sql)
                   for sql in guarded) >= 2


def test_bad_frame_leaves_no_recording(frame_writer, review_db, monkeypatch):
    writer, _, root, _ = frame_writer

    @contextmanager
    def invalid(*args, **kwargs):
        yield SimpleNamespace(status_code=200, headers={}, iter_raw=lambda **kw: [b'invalid'])

    monkeypatch.setattr(writer.httpx, 'stream', invalid)
    assert capture(frame_writer) is False
    # B256 creates both permanent locks before the first folder guard is returned.
    assert set(root.rglob('*')) <= {root / '.locks', root / '.locks/media.lock', root / '.locks/work.lock'}
    assert review_db.scalar(text('SELECT count(*) FROM timelapse_publications')) == 0


@pytest.mark.parametrize('result', ['valid', 'refused', 'exception'])
def test_recovery_publishes_only_pending_frame(frame_writer, review_db, monkeypatch, result):
    writer, _, root, _ = frame_writer
    with monkeypatch.context() as patch:
        patch.setattr(FrameJournal, 'resume', lambda *args: False)
        assert capture(frame_writer) is False
    pending, = root.glob('publish_*/output.jpg')
    inode = pending.stat().st_ino
    fetched = []
    stream = writer.httpx.stream

    @contextmanager
    def camera(*args, **kwargs):
        fetched.append(True)
        if result == 'exception':
            raise OSError('Camera unavailable')
        with stream(*args, **kwargs) as response:
            if result == 'refused':
                response.status_code = 503
            yield response

    monkeypatch.setattr(writer.httpx, 'stream', camera)
    assert capture(frame_writer) is True
    assert fetched == [True]
    saved, = root.rglob('*.jpg')
    assert saved.stat().st_ino == inode and saved.name == 'frame_000001.jpg'
    assert review_db.execute(text('SELECT phase FROM timelapse_publications')).scalars().all() == ['complete']


@pytest.mark.parametrize('wait, error', [(0, MediaGuardBusy), (.02, MediaGuardTimeout)])
def test_busy_guard_message(frame_writer, wait, error):
    _, tid, root, _ = frame_writer
    with acquire_media_guard(root, tid), pytest.raises(error) as caught:
        acquire_media_guard(root, tid, wait_seconds=wait)
    assert type(caught.value) is error
    assert str(caught.value) == 'Media lock is held by another operation'


def test_guard_identity_message(frame_writer):
    _, tid, root, _ = frame_writer
    with acquire_media_guard(root, tid):
        (root / '.locks/media.lock').chmod(0o644)
        with pytest.raises(MediaGuardUnavailable) as caught:
            acquire_media_guard(root, tid)
    assert type(caught.value) is MediaGuardUnavailable
    assert str(caught.value) == 'Media operation ownership could not be confirmed'


@contextmanager
def briefly_held(root, tid):
    guard = acquire_media_guard(root, tid)
    timer = Timer(.3, guard.close)
    timer.start()
    try:
        yield
    finally:
        timer.join()


def test_frame_waits_for_short_hold(frame_writer):
    _, tid, root, _ = frame_writer
    with briefly_held(root, tid):
        assert capture(frame_writer) is True
    assert len(list(root.glob('frames_*/*.jpg'))) == 1


def test_frame_timeout_leaves_no_partial_file(frame_writer):
    _, tid, root, _ = frame_writer
    with acquire_media_guard(root, tid):
        start = time.monotonic()
        assert capture(frame_writer) is False
        assert time.monotonic() - start >= 1.9
    assert list(root.iterdir()) == [root / '.locks']


@pytest.mark.parametrize('attempt', [1, 2])
def test_read_waits_for_short_hold(recording, monkeypatch, attempt):
    read, root, tid = recording
    waits = []

    def contend(*args, **kwargs):
        waits.append(kwargs.get('wait_seconds'))
        if len(waits) == attempt:
            with briefly_held(root, tid):
                return acquire_media_guard(*args, **kwargs)
        return acquire_media_guard(*args, **kwargs)

    monkeypatch.setattr(timelapse_read_lease, 'acquire_media_guard', contend)
    response = read('download')
    assert response.status_code == 200
    assert response.content == next(root.glob('encode_*.mp4')).read_bytes()
    assert waits == [2, 2]


@pytest.mark.parametrize('attempt, wait', [(1, True), (1, False), (2, True)])
def test_busy_read_is_retriable(recording, monkeypatch, attempt, wait):
    read, root, tid = recording
    waits = []

    def contend(*args, **kwargs):
        waits.append(kwargs.get('wait_seconds'))
        if len(waits) == attempt:
            with acquire_media_guard(root, tid):
                return acquire_media_guard(*args, **kwargs) if wait else acquire_media_guard(*args)
        return acquire_media_guard(*args, **kwargs)

    monkeypatch.setattr(timelapse_read_lease, 'acquire_media_guard', contend)
    start = time.monotonic()
    response = read()
    assert waits == [2] * attempt
    if wait:
        assert time.monotonic() - start >= 1.9
    assert response.status_code == 503
    assert response.headers.get('Retry-After') == '1'
    error = response.json()['error']
    assert error['code'] == 'http_error' and error['retriable'] is True
    assert 'try again' in error['detail'].lower()


@pytest.mark.parametrize('seconds', [.2, 0])
def test_second_wait_respects_verification_deadline(recording, monkeypatch, seconds):
    read, root, tid = recording
    budget = timelapse_read_lease.VerificationBudget()
    monkeypatch.setattr(timelapse_read_lease, 'VerificationBudget', lambda: budget)
    pread = timelapse_read_lease.os.pread
    holders, waits = [], []

    def finish_hash(*args):
        data = pread(*args)
        # The synthetic recording fits in one chunk. Contend only after the first guard exits.
        guard = acquire_media_guard(root, tid)
        timer = Timer(1, guard.close)
        holders.append(timer)
        timer.start()
        budget.deadline = time.monotonic() + seconds
        return data

    def acquire(*args, **kwargs):
        waits.append(kwargs.get('wait_seconds'))
        return acquire_media_guard(*args, **kwargs)

    monkeypatch.setattr(timelapse_read_lease.os, 'pread', finish_hash)
    monkeypatch.setattr(timelapse_read_lease, 'acquire_media_guard', acquire)
    try:
        start = time.monotonic()
        response = read()
        assert time.monotonic() - start < .5
    finally:
        for timer in holders:
            timer.join()
    assert len(holders) == 1
    assert response.status_code == 503
    if seconds:
        assert waits[0] == 2 and 0 < waits[1] <= seconds
    else:
        assert waits == [2]
        assert 'manifest_limit' in response.json()['detail']
        assert response.json()['error']['retriable'] is False
        assert 'Retry-After' not in response.headers


@pytest.mark.parametrize('change', ['object_changed', 'unsafe_lock'])
def test_unverified_media_is_not_retriable(recording, change):
    read, root, _ = recording
    if change == 'object_changed':
        video = next(root.glob('encode_*.mp4'))
        video.write_bytes(bytes(video.stat().st_size))
    else:
        (root / '.locks/media.lock').chmod(0o644)
    response = read()
    assert response.status_code == 503
    assert 'Retry-After' not in response.headers
    assert response.json()['error']['retriable'] is False
    if change == 'object_changed':
        assert change in response.json()['detail']
