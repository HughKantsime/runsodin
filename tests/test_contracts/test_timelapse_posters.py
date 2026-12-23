"""B31. Real publication, admission, cache and HTTP. Synthetic media codecs only."""
import os
import resource
import secrets
import subprocess
from types import MappingProxyType, SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from core import media_poster_capability as capability, timelapse_poster_worker as worker
from core.media_process_dispatch import prepare
from modules.archives import timelapse_posters as posters
from tests.test_contracts.test_timelapse_route_activation import (
    activated, prepared_source, encoder, frame_writer, review_db, owned_runtime,
)
from tests.test_contracts.test_timelapse_encoder_publication import encode
from tests.test_contracts.test_timelapse_content_audience import media_app, _managed_media
from tests.test_contracts.test_timelapse_archive_playback import archive, copied, unconfigured, saved

JPEG = b'\xff\xd8synthetic picture\xff\xd9'


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    folder = tmp_path / 'timelapse_posters'
    monkeypatch.setattr(posters, 'DIRECTORY', folder)
    return folder


def put(cache, nonce):
    cache.mkdir(mode=0o700, exist_ok=True)
    path = cache / (nonce + '.jpg')
    path.write_bytes(JPEG)
    return path


def test_fixed_codec_arguments_limits_and_deadline(monkeypatch):
    limits = {}
    monkeypatch.setattr(resource, 'setrlimit', limits.__setitem__)
    worker.limits()
    assert limits == {kind: (value, value) for kind, value in (
        (resource.RLIMIT_FSIZE, 4 * 1024**2), (resource.RLIMIT_AS, 1024**3),
        (resource.RLIMIT_CPU, 30), (resource.RLIMIT_NOFILE, 64), (resource.RLIMIT_CORE, 0))}
    args = worker.command(17)
    assert args[:2] == ['/usr/bin/ffmpeg', '-nostdin']
    for key, value in [('-sseof', '-0.5'), ('-i', '/proc/self/fd/17'), ('-threads', '2'),
                       ('-protocol_whitelist', 'file'), ('-frames:v', '1'), ('-vf', r'scale=min(640\,iw):-1'),
                       ('-map_metadata', '-1'), ('-c:v', 'mjpeg'), ('-q:v', '4')]:
        assert args[args.index(key) + 1] == value
    assert args[-1] == 'pipe:1'
    assert capability.TIMEOUT == 30


@pytest.mark.parametrize('outcome', ['success', 'failed', 'timeout'])
def test_codec_launch_keeps_descriptor_and_reaps_on_timeout(tmp_path, monkeypatch, outcome):
    path = tmp_path / 'video'
    path.write_bytes(b'owned source')
    monkeypatch.setattr(worker, 'sys', SimpleNamespace(platform='linux'))
    monkeypatch.setattr(worker, 'limits', Mock())
    monkeypatch.setattr(worker, 'time', SimpleNamespace(monotonic=lambda: 100))
    monkeypatch.setattr(worker, 'read_message', lambda *args: 125)
    process = Mock(stdin=None, stdout=None)
    if outcome == 'timeout':
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired('ffmpeg', 25), -9]
    else:
        process.poll.return_value = process.wait.return_value = 1 if outcome == 'failed' else 0
    popen = Mock(return_value=process)
    monkeypatch.setattr(worker.subprocess, 'Popen', popen)
    with path.open('rb') as stream:
        fd = stream.fileno()
        if outcome == 'success':
            worker.run(10, 11, fd)
        else:
            with pytest.raises(subprocess.TimeoutExpired if outcome == 'timeout' else ValueError):
                worker.run(10, 11, fd)
        popen.assert_called_once_with(worker.command(fd), stdin=subprocess.DEVNULL, stdout=11,
                                      stderr=subprocess.DEVNULL, pass_fds=(fd,))
    worker.limits.assert_called_once()
    assert process.wait.call_args_list[0].kwargs == {'timeout': 25}
    if outcome == 'timeout':
        process.kill.assert_called_once()
        assert process.wait.call_count == 2
    else:
        process.kill.assert_not_called()


def test_only_fixed_readonly_descriptor_can_cross_the_anchor(tmp_path):
    path = tmp_path / 'video'
    path.write_bytes(b'owned source')
    with path.open('rb') as source, path.open('rb+') as writable:
        def cap(stream):
            fd = stream.fileno()
            return capability.MediaPosterCapability(capability.ReadLease(fd, MappingProxyType(capability.identity(fd))))
        with pytest.raises(ValueError):
            prepare(cap(writable), capability.worker_command())
        with pytest.raises(ValueError):
            prepare(cap(source), ['/usr/bin/ffmpeg'])
        _, fds, record = prepare(cap(source), capability.worker_command())
        try:
            assert capability.validate_envelope(record) == fds
            record['roles'].append('output')
            with pytest.raises(ValueError):
                capability.validate_envelope(record)
        finally:
            os.close(fds[0])


@pytest.mark.parametrize('timeout', [False, True])
def test_bounded_pipe_and_retirement(tmp_path, monkeypatch, timeout):
    path = tmp_path / 'input'
    path.write_bytes(b'owned source')
    retired = []
    class Group:
        def __init__(self, argv, *, channels, media, defer_start):
            assert argv == capability.worker_command() and defer_start
            self.result = os.dup(channels['result'])
            self.request = os.dup(channels['input'])
        def arm(self):
            self.deadline = float(os.read(self.request, 64))
            assert 29 < self.deadline - capability.time.monotonic() <= 30
            os.close(self.request)
            os.write(self.result, JPEG)
            os.close(self.result)
            return SimpleNamespace(worker_started=True)
        def wait_worker(self, deadline):
            assert deadline == self.deadline
            return SimpleNamespace(worker_exited_normally=True)
        def retire(self):
            retired.append(True)
            return SimpleNamespace(group_empty=True, channels_closed=True, media_copies_closed=True)
    monkeypatch.setattr(capability, 'OwnedSenderGroup', Group)
    with path.open('rb') as source:
        if timeout:
            monkeypatch.setattr(capability.select, 'select', lambda *args: ([], [], []))
            with pytest.raises(TimeoutError):
                capability.render_poster(source.fileno())
        else:
            assert capability.render_poster(source.fileno()) == JPEG
    assert retired


@pytest.mark.parametrize('fail', [False, True])
def test_after_publication_atomic_picture_or_quiet_recording_success(encoder, review_db, cache, monkeypatch, caplog, fail):
    writer, tid, root, old, *_ = encoder
    consumer = posters.PosterWorker(review_db.get_bind(), root, 30)
    monkeypatch.setattr(writer, '_poster_worker', consumer)
    assert encode(encoder)
    assert consumer.jobs.get_nowait() == tid
    nonce = review_db.execute(text('SELECT ownership_operation_id FROM timelapses WHERE id=:tid'), {'tid': tid}).scalar_one()
    review_db.rollback()
    assert nonce != old
    def codec(fd):
        assert os.pread(fd, 64, 0) == b'explicit synthetic MP4 phase evidence'
        if fail:
            raise ValueError('private-file-name')
        return JPEG
    monkeypatch.setattr(posters, 'render_poster', codec)
    before = set(root.rglob('*'))
    rename, sync = os.replace, os.fsync
    synced = []
    def replace(src, dst, **kwargs):
        assert src.endswith('.part') and dst == nonce + '.jpg'
        assert kwargs['src_dir_fd'] == kwargs['dst_dir_fd']
        assert (cache / src).stat().st_ino in synced
        assert (cache / src).read_bytes() == JPEG
        rename(src, dst, **kwargs)
    monkeypatch.setattr(os, 'replace', replace)
    monkeypatch.setattr(os, 'fsync', lambda fd: (synced.append(os.fstat(fd).st_ino), sync(fd))[1])
    consumer.cycle(tid)
    assert review_db.execute(text('SELECT status FROM timelapses WHERE id=:tid'), {'tid': tid}).scalar_one() == 'ready'
    assert before == set(root.rglob('*'))
    if fail:
        assert list(cache.iterdir()) == []
        assert caplog.messages == ['Could not make a timelapse picture']
    else:
        picture, = cache.iterdir()
        assert picture.name == nonce + '.jpg' and picture.read_bytes() == JPEG
        assert cache.stat().st_mode & 0o777 == 0o700 and picture.stat().st_mode & 0o777 == 0o600


def test_catch_up_skips_unreadable_and_retries_after_six_hours(prepared_source, cache, monkeypatch):
    engine, root, tid, _, nonce = prepared_source
    with engine.begin() as db:
        db.execute(text("""INSERT INTO timelapses(id,printer_id,filename,status,frame_count,ownership_operation_id)
                         VALUES(999,77,'missing.mp4','ready',3,'unreadable')"""))
    clock = SimpleNamespace(monotonic=lambda: 100)
    monkeypatch.setattr(posters, 'time', clock)
    codec = Mock(return_value=JPEG)
    monkeypatch.setattr(posters, 'render_poster', codec)
    consumer = posters.PosterWorker(engine, root, 30)
    consumer.cycle()
    codec.assert_not_called()
    assert consumer.retry == {'unreadable': 21700} and not list(cache.iterdir())
    consumer.cycle()
    codec.assert_called_once()
    assert (cache / (nonce + '.jpg')).read_bytes() == JPEG
    clock.monotonic = lambda: 21699
    consumer.cycle()
    assert consumer.retry['unreadable'] == 21700
    clock.monotonic = lambda: 21700
    consumer.cycle()
    assert consumer.retry['unreadable'] == 43300


def test_reject_changed_video_before_codec(prepared_source, cache, monkeypatch):
    engine, root, tid, _, nonce = prepared_source
    video, = root.glob('encode_*.mp4')
    video.write_bytes(b'x' * video.stat().st_size)
    monkeypatch.setattr(posters, 'render_poster', lambda fd: pytest.fail('unverified video'))
    consumer = posters.PosterWorker(engine, root, 30)
    consumer.cycle()
    assert nonce in consumer.retry and not list(cache.iterdir())


def test_archive_only_and_offline_skip(archive, copied, cache, monkeypatch, caplog):
    archiver, folder, engine, root, tid, nonce, *_ = archive
    archiver.run_once(engine, root)
    assert saved(archive)['original'] == 'removed'
    consumer = posters.PosterWorker(engine, root, 30)
    def codec(fd):
        assert os.path.samestat(os.fstat(fd), copied[1].stat())
        assert os.pread(fd, 100, 0) == copied[1].read_bytes()
        return JPEG
    monkeypatch.setattr(posters, 'render_poster', codec)
    consumer.cycle()
    picture = cache / (nonce + '.jpg')
    assert picture.read_bytes() == JPEG and not list(folder.rglob('*.jpg'))
    picture.unlink()
    (folder / '.odin-archive').unlink()
    caplog.clear()
    consumer.cycle()
    assert not picture.exists() and nonce in consumer.retry and not caplog.messages


def test_sweep_plain_orphans_only_and_refuse_directory_symlink(prepared_source, cache):
    engine, root, tid, _, nonce = prepared_source
    current = put(cache, nonce)
    orphan = put(cache, 'old-version')
    temp = cache / 'failed.part'
    temp.write_bytes(b'partial')
    nested = cache / 'nested'
    nested.mkdir()
    untouched = put(nested, 'keep')
    link = cache / 'link.jpg'
    link.symlink_to(untouched)
    consumer = posters.PosterWorker(engine, root, 30)
    consumer.cycle()
    assert not orphan.exists() and not temp.exists()
    assert current.exists() and link.is_symlink() and untouched.exists()
    target = cache.with_name('elsewhere')
    cache.rename(target)
    cache.symlink_to(target, target_is_directory=True)
    extra = put(target, 'other')
    with pytest.raises(OSError):
        consumer.cycle()
    posters.remove_poster(nonce)
    assert extra.exists() and current.exists() and not posters.poster_versions()


@pytest.mark.parametrize('nonce', [None, 123, b'picture', '../picture', ''])
def test_remove_ignores_missing_or_invalid_nonce(monkeypatch, nonce):
    monkeypatch.setattr(posters, '_directory', lambda: pytest.fail('invalid nonce reached the cache'))
    posters.remove_poster(nonce)


@pytest.mark.parametrize('nonce,retired', [('current', 'retired'), (None, None), ('../other', None), (b'current', None)])
def test_retired_or_invalid_version_is_missing_before_file_access(monkeypatch, nonce, retired):
    row = SimpleNamespace(status='ready', ownership_operation_id=nonce, retirement_operation_id=retired)
    monkeypatch.setattr(posters, '_directory', lambda: pytest.fail('invalid recording reached the cache'))
    with pytest.raises(HTTPException) as error:
        posters.read_poster(row, None)
    assert error.value.status_code == 404


def test_list_detail_conditional_head_no_audit_and_delete(activated, cache, monkeypatch):
    client, engine, root, tid, nonce, token = activated
    client.cookies.set('session', token)
    url = f'/timelapses/{tid}'
    poster = url + '/poster'
    etag = f'"{nonce}"'
    def count():
        with engine.connect() as db:
            return db.execute(text('SELECT count(*) FROM audit_logs')).scalar_one()
    before = count()
    assert client.get(poster).status_code == 404
    put(cache, 'old')
    assert client.get(poster, headers={'If-None-Match': etag}).status_code == 404
    assert client.get(url).json()['has_poster'] is False
    assert client.get('/timelapses').json()['timelapses'][0]['has_poster'] is False
    path = put(cache, nonce)
    scan = Mock(wraps=posters._files)
    monkeypatch.setattr(posters, '_files', scan)
    for row in (client.get('/timelapses').json()['timelapses'][0], client.get(url).json()):
        assert row['has_poster'] is True and row['poster_version'] == nonce
    assert scan.call_count == 2
    for method in ('GET', 'HEAD'):
        result = client.request(method, poster, params={'version': etag})
        assert result.status_code == 200 and result.content == (JPEG if method == 'GET' else b'')
        assert result.headers['etag'] == etag
        assert result.headers['content-type'] == 'image/jpeg'
        assert result.headers['content-length'] == str(len(JPEG))
        assert result.headers['cache-control'] == 'private, no-cache'
        assert result.headers['x-content-type-options'] == 'nosniff'
        result = client.request(method, poster, headers={'If-None-Match': etag})
        assert result.status_code == 304 and result.headers['etag'] == etag and not result.content
    for version, status in [('wrong', 400), (['"a"', '"b"'], 400), ('"stale"', 412)]:
        assert client.get(poster, params={'version': version}).status_code == status
    assert count() == before
    assert client.delete(url, headers={'If-Match': '"wrong"'}).status_code == 412 and path.exists()
    assert client.delete(url, headers={'If-Match': etag}).status_code == 204
    assert not path.exists() and client.get(poster).status_code == 404


def test_not_ready_or_symlink_never_served(activated, cache):
    client, engine, root, tid, nonce, token = activated
    client.cookies.set('session', token)
    url = f'/timelapses/{tid}/poster'
    (cache / (nonce + '.jpg')).symlink_to(put(cache, 'other'))
    assert client.get(url).status_code == 404
    (cache / (nonce + '.jpg')).unlink()
    put(cache, nonce)
    with engine.begin() as db:
        db.execute(text("UPDATE timelapses SET status='deleting' WHERE id=:id"), {'id': tid})
    assert client.get(url).status_code == 404


def test_picture_reads_never_fence_authorization(activated, cache, monkeypatch):
    from core.registry import registry
    from modules.archives import timelapse_action_authority, timelapse_read_lease
    client, _, _, tid, nonce, token = activated
    client.cookies.set('session', token)
    put(cache, nonce)
    def forbidden(*args, **kwargs):
        pytest.fail('picture request took the authorization fence')
    for module in (posters, timelapse_action_authority, timelapse_read_lease):
        monkeypatch.setattr(module, 'fence_authorization', forbidden)
    url = f'/timelapses/{tid}/poster'
    for method in ('GET', 'HEAD'):
        assert client.request(method, url).status_code == 200
        assert client.request(method, url, headers={'If-None-Match': f'"{nonce}"'}).status_code == 304
    monkeypatch.delitem(registry._providers, 'TimelapseMediaProvider')
    assert client.get(url).content == JPEG


def test_query_token_cannot_authenticate_picture_or_details(activated, cache):
    client, _, _, tid, nonce, token = activated
    put(cache, nonce)
    url = f'/timelapses/{tid}'
    assert client.get(url, params={'token': token}).status_code == 401
    for method in ('GET', 'HEAD'):
        assert client.request(method, url + '/poster', params={'token': token}).status_code == 401


def test_scoped_token_matches_details(activated, cache):
    from core.auth import hash_password
    client, engine, root, tid, nonce, token = activated
    put(cache, nonce)
    key = 'odin_' + secrets.token_hex(24)
    with engine.begin() as db:
        db.execute(text("INSERT INTO api_tokens(name,user_id,token_prefix,token_hash,scopes) VALUES('test',3,:prefix,:hash,:scopes)"),
                   {'prefix': key[:10], 'hash': hash_password(key), 'scopes': '["read:printers"]'})
    def check(status, **kwargs):
        for path in ('', '/poster'):
            assert client.get(f'/timelapses/{tid}{path}', **kwargs).status_code == status
    check(401)
    check(200, headers={'X-API-Key': key})
    with engine.begin() as db:
        db.execute(text("UPDATE api_tokens SET scopes=:scopes WHERE token_prefix=:prefix"),
                   {'prefix': key[:10], 'scopes': '["read:models"]'})
    check(403, headers={'X-API-Key': key})


@pytest.mark.parametrize('education,org,shared,uid,status', [
    (False, 1, False, 1, 200), (False, 2, False, 1, 404), (False, None, True, 1, 200),
    (True, 1, False, 1, 200), (True, 1, False, 2, 200), (True, 1, False, 4, 404),
])
def test_viewer_audience_matches_details(media_app, review_db, monkeypatch, tmp_path, cache, education, org, shared, uid, status):
    client, current, *_ = media_app
    tid = _managed_media(media_app, review_db, monkeypatch, tmp_path, education=education, org=org, shared=shared)
    current['principal'].update(id=uid, role='viewer')
    nonce = review_db.execute(text('SELECT ownership_operation_id FROM timelapses WHERE id=:id'), {'id': tid}).scalar_one()
    review_db.rollback()
    put(cache, nonce)
    for path in ('', '/poster'):
        assert client.get(f'/timelapses/{tid}{path}').status_code == status
    if status == 404:
        assert client.get(f'/timelapses/{tid}/poster', headers={'If-None-Match': f'"{nonce}"'}).status_code == 404


def test_retention_removes_picture_immediately(prepared_source, cache):
    from modules.archives.controlled_retention import purge_due
    from tests.test_contracts.test_controlled_parts_retention import mark
    engine, root, tid, _, nonce = prepared_source
    path = put(cache, nonce)
    mark(engine, tid)
    assert purge_due(engine, root) == 1
    assert not path.exists()


def test_retirement_during_render_cannot_recreate_picture(activated, cache, monkeypatch):
    client, engine, root, tid, nonce, token = activated
    def codec(source):
        headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
        assert client.delete(f'/timelapses/{tid}', headers=headers).status_code == 204
        return JPEG
    monkeypatch.setattr(posters, 'render_poster', codec)
    posters.make_poster(engine, root, tid, nonce)
    assert list(cache.iterdir()) == []


def test_rename_failure_cleans_partial_and_keeps_current_picture(prepared_source, cache, monkeypatch):
    engine, root, tid, _, nonce = prepared_source
    path = put(cache, nonce)
    monkeypatch.setattr(posters, 'render_poster', lambda source: JPEG + b'new')
    monkeypatch.setattr(os, 'replace', Mock(side_effect=OSError))
    with pytest.raises(OSError):
        posters.make_poster(engine, root, tid, nonce)
    assert list(cache.iterdir()) == [path] and path.read_bytes() == JPEG


def test_security_middleware_allows_only_successful_picture_revalidation(activated, cache, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session
    from core.app import _register_http_middleware
    from core.middleware.audit_actor import AuditActorMiddleware
    from modules.printers import camera_routes

    original, engine, root, tid, nonce, token = activated
    monkeypatch.setattr('core.db.SessionLocal', lambda: Session(engine))
    app = FastAPI()
    app.add_middleware(AuditActorMiddleware)
    app.dependency_overrides.update(original.app.dependency_overrides)
    for prefix in ('/api', '/api/v1'):
        app.include_router(camera_routes.router, prefix=prefix)
    _register_http_middleware(app)
    path = put(cache, nonce)
    with TestClient(app, client=('127.0.0.1', 50123)) as client:
        client.cookies.set('session', token)
        for prefix in ('/api', '/api/v1'):
            url = f'{prefix}/timelapses/{tid}/poster'
            for method in ('GET', 'HEAD'):
                response = client.request(method, url)
                assert response.status_code == 200 and response.headers['cache-control'] == 'private, no-cache'
                cached = client.request(method, url, headers={'If-None-Match': response.headers['etag']})
                assert cached.status_code == 304 and cached.headers['cache-control'] == 'private, no-cache'
            video = client.head(f'{prefix}/timelapses/{tid}/video')
            assert video.status_code == 200 and video.headers['cache-control'] == 'no-store'
        path.unlink()
        missing = client.get(url, headers={'If-None-Match': f'"{nonce}"'})
        assert missing.status_code == 404 and missing.headers['cache-control'] == 'no-store'
        client.cookies.clear()
        denied = client.get(url)
        assert denied.status_code == 401 and denied.headers['cache-control'] == 'no-store'
