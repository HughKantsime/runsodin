"""Real media guard contention with a synthetic camera and in-process HTTP reads."""
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event, Timer
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from core.app_errors import register_error_handlers
from core.timelapse_media_lock import acquire_media_guard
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


def test_bad_frame_never_takes_guard(frame_writer, monkeypatch):
    writer, _, root, _ = frame_writer

    @contextmanager
    def invalid(*args, **kwargs):
        yield SimpleNamespace(status_code=200, headers={}, iter_raw=lambda **kw: [b'invalid'])

    monkeypatch.setattr(writer.httpx, 'stream', invalid)
    monkeypatch.setattr(timelapse_frame_capture, 'acquire_media_guard',
                        lambda *a, **kw: pytest.fail('Invalid frame reached media guard'))
    assert capture(frame_writer) is False
    assert not list(root.iterdir())


def test_recovery_discards_new_frame(frame_writer, monkeypatch):
    writer, _, root, _ = frame_writer
    with monkeypatch.context() as patch:
        patch.setattr(FrameJournal, 'resume', lambda *args: False)
        assert capture(frame_writer) is False
    pending, = root.glob('publish_*/output.jpg')
    inode = pending.stat().st_ino
    fetched = []
    camera_hook(monkeypatch, writer, lambda: fetched.append(True))
    assert capture(frame_writer) is True
    assert fetched == [True]
    saved, = root.rglob('*.jpg')
    assert saved.stat().st_ino == inode and saved.name == 'frame_000001.jpg'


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


@pytest.mark.parametrize('wait', [True, False], ids=['timeout', 'nonblocking'])
def test_busy_read_is_retriable(recording, monkeypatch, wait):
    read, root, tid = recording
    if not wait:
        monkeypatch.setattr(timelapse_read_lease, 'acquire_media_guard',
                            lambda *args, **kwargs: acquire_media_guard(*args))
    with acquire_media_guard(root, tid):
        start = time.monotonic()
        response = read()
        if wait:
            assert time.monotonic() - start >= 1.9
    assert response.status_code == 503
    assert response.headers.get('Retry-After') == '1'
    error = response.json()['error']
    assert error['code'] == 'http_error' and error['retriable'] is True
    assert 'try again' in error['detail'].lower()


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
