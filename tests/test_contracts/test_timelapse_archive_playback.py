"""Release, read, restore and retire a real published recording."""
import json
import os
import threading
import time
from datetime import timedelta
from importlib import import_module

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_timelapse_archive import (
    activated, archive, edit, encoder as base_encoder, frame_writer, native_engine, owned_postgres,
    owned_runtime, pg_engine, prepared_source, pytestmark, review_db, unconfigured,
)


def video_codec(data):
    from core.timelapse_media_worker import file_facts

    def codec(group, manifest, **kwargs):
        fd = kwargs['output_fd']
        assert os.write(fd, data) == len(data)
        os.fsync(fd)
        os.fsync(kwargs['private_parent_fd'])
        return file_facts(fd)
    return codec


@pytest.fixture
def encoder(base_encoder, request, monkeypatch):
    if getattr(request, 'param', None) == 'large':
        monkeypatch.setattr(base_encoder[4], 'complete_media_transport', video_codec(b'video' * 500000))
    return base_encoder


def saved(archive):
    worker, _, engine, _, _, nonce, *_ = archive
    with engine.connect() as c:
        return c.execute(worker.copies.select().where(worker.copies.c.nonce == nonce)).mappings().one()


def enable(archive):
    worker, _, engine, root, _, nonce, *_ = archive
    with Session(engine) as db:
        worker.configure(db, root, True, 0, remove_original=True)
        db.execute(worker.copies.update().where(worker.copies.c.nonce == nonce).values(
            verified_at=worker.now() - timedelta(hours=25)))
        db.commit()


@pytest.fixture
def copied(archive):
    worker, folder, engine, root, *_ = archive
    worker.run_once(engine, root)
    enable(archive)
    return next(root.glob('encode_*.mp4')), next(folder.glob('*/*.mp4'))


def test_in_place_read_and_restore(archive, copied):
    worker, folder, engine, root, tid, nonce, client, headers = archive
    video, copy = copied
    original, before = video.read_bytes(), video.stat()
    with Session(engine) as db:
        assert worker.status(db, root)['eligible'] == 1
        row = worker.plan(db, True, 0)
        marker = worker.policy(db)[2]
    with worker.storage.folder(root, marker) as (directory, _):
        worker.process(engine, root, directory, marker, row, True, threading.Event())
    after = video.stat()
    assert saved(archive)['original'] == 'removed'
    assert video.read_bytes() == bytes(len(original))
    assert after.st_blocks < before.st_blocks
    for key in ('st_ino', 'st_size', 'st_mtime_ns', 'st_uid', 'st_gid', 'st_nlink', 'st_mode'):
        assert getattr(after, key) == getattr(before, key)
    path = f'/timelapses/{tid}'
    match = {**headers, 'If-Match': f'"{nonce}"'}
    for route in ('stream', 'download', 'video'):
        response = client.get(path + '/' + route, headers={**headers, 'Range': 'bytes=1-3'})
        assert response.status_code == 206 and response.content == original[1:4]
        assert response.headers['etag'] == match['If-Match']
        assert client.head(path + '/' + route, headers=headers).status_code == 200
    assert client.get(path + '/stream?version=%22old%22', headers=headers).status_code == 412
    for kind in ('speed', 'trim'):
        response = client.post(path + '/' + kind, headers=match,
                               json={'operation_id': 'a'*32, 'multiplier': 2, 'end_seconds': 1})
        assert response.status_code == 409 and 'Bring this recording back' in response.text
    assert client.post(path + '/restore', headers=match).status_code == 202
    assert saved(archive)['original'] == 'restoring' and video.read_bytes() == bytes(len(original))
    with engine.connect() as db:
        actor, name, kind, details = db.execute(text(
            "SELECT actor_user_id,actor_username,actor_auth_kind,details FROM audit_logs "
            "WHERE action='timelapse.archive_restoring'")).one()
        assert actor == 3 and name and kind == 'bearer_jwt'
        details = json.loads(details) if isinstance(details, str) else details
        assert details == {'version': nonce, 'actor_id': actor, 'auth_kind': kind}
    worker.run_once(engine, root)
    assert video.read_bytes() == copy.read_bytes() == original and video.stat().st_ino == before.st_ino
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'present'
    assert client.delete(path, headers=match).status_code == 204


@pytest.mark.parametrize('offline', [True, False])
def test_retire_hole(archive, copied, offline):
    worker, folder, engine, root, tid, nonce, client, headers = archive
    video, copy = copied
    worker.run_once(engine, root)
    marker = folder / '.odin-archive'
    if offline:
        marker.rename(folder / 'hidden')
        result = client.get(f'/timelapses/{tid}/stream', headers=headers)
        assert result.status_code == 503 and result.json()['detail']['code'] == 'timelapse_archive_offline'
    assert client.delete(f'/timelapses/{tid}', headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 204
    assert not video.exists() and saved(archive)['phase'] == 'delete_pending'
    if offline:
        worker.run_once(engine, root)
        assert copy.exists()
        (folder / 'hidden').rename(marker)
    worker.run_once(engine, root)
    assert not copy.exists()


@pytest.mark.parametrize('boundary', ['intent', 'empty', 'full', 'time', 'sync', 'audit'])
def test_release_restart(archive, copied, boundary, monkeypatch):
    worker, _, engine, root, *_ = archive
    video, copy = copied
    ino = video.stat().st_ino
    fn = dict(intent='ftruncate', empty='ftruncate', full='ftruncate', time='utime', sync='fsync')
    with monkeypatch.context() as patch:
        if boundary == 'audit':
            from modules.archives import timelapse_facts_recheck as facts
            patch.setattr(facts, 'log_audit', lambda *a, **kw: crash())
        else:
            original = getattr(os, fn[boundary])

            def interrupt(fd, *args, **kwargs):
                match = isinstance(fd, int) and os.fstat(fd).st_ino == ino
                if match and boundary == 'intent':
                    crash()
                result = original(fd, *args, **kwargs)
                if match and (boundary not in ('empty', 'full') or bool(args[0]) == (boundary == 'full')):
                    crash()
                return result
            patch.setattr(os, fn[boundary], interrupt)
        with pytest.raises(SystemExit):
            worker.run_once(engine, root)
    assert saved(archive)['original'] == 'removing'
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'removed' and video.read_bytes() == bytes(copy.stat().st_size)


def crash():
    raise SystemExit


@pytest.mark.parametrize('missing_row', [False, True])
def test_old_backup(archive, copied, missing_row):
    worker, _, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    with engine.begin() as db:
        db.execute(worker.copies.delete() if missing_row else worker.copies.update().values(original='present'))
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).status_code == 503
    with engine.begin() as db:
        import_module('core.schema.migrations.102_timelapse_original').after_restore(db)
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'removed'
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).content == copied[1].read_bytes()


def restrict(engine, tid):
    from tests.test_contracts.test_controlled_parts_retention import mark
    mark(engine, tid)


RESTORE_STEPS = ['intent', 'partial', 'written', 'time', 'sync', 'audit', 'commit']


@pytest.mark.parametrize('policy,boundary', [(False, step) for step in RESTORE_STEPS] +
                         [(True, step) for step in [*RESTORE_STEPS, 'unlink']])
def test_restore_restart(archive, copied, edit, monkeypatch, policy, boundary):
    from modules.archives import timelapse_facts_recheck as facts
    from modules.archives.timelapse_original import bring_back
    worker, _, engine, root, tid, nonce, *_ = archive
    video, copy = copied
    original, before = video.read_bytes(), video.stat()
    worker.run_once(engine, root)
    if policy:
        restrict(engine, tid)
    else:
        bring_back(engine, root, tid, edit[-1], nonce)
        assert saved(archive)['original'] == 'restoring'
    with monkeypatch.context() as patch:
        if boundary in ('commit', 'unlink'):
            if boundary == 'commit':
                commit = Session.commit

                def interrupt(db):
                    commit(db)
                    if saved(archive)['original'] == 'present':
                        crash()
                patch.setattr(Session, 'commit', interrupt)
            else:
                worker.run_once(engine, root)
                unlink = os.unlink

                def interrupt(path, **kw):
                    unlink(path, **kw)
                    if path == copy.name:
                        crash()
                patch.setattr(os, 'unlink', interrupt)
        elif boundary == 'audit':
            patch.setattr(facts, 'log_audit', lambda *a, **kw: crash())
        else:
            name = {'time': 'utime', 'sync': 'fsync'}.get(boundary, 'pwrite')
            actual = getattr(os, name)

            def interrupt(fd, *args, **kw):
                if isinstance(fd, int) and os.fstat(fd).st_ino == before.st_ino:
                    if boundary == 'partial':
                        actual(fd, args[0][:2], args[1])
                    elif boundary != 'intent':
                        actual(fd, *args, **kw)
                    crash()
                return actual(fd, *args, **kw)
            patch.setattr(os, name, interrupt)
        with pytest.raises(SystemExit):
            worker.run_once(engine, root)
    if boundary not in ('commit', 'unlink'):
        assert saved(archive)['original'] == 'restoring'
        assert copy.read_bytes() == original
        with Session(engine) as db:
            worker._next_review.clear()
            worker.review_receipts(db)
            assert saved(archive)['phase'] == 'verified'
        worker.run_once(engine, root)
    assert saved(archive)['original'] == 'present'
    assert video.stat().st_ino == before.st_ino and video.stat().st_mtime_ns == before.st_mtime_ns
    assert video.read_bytes() == original
    worker.run_once(engine, root)
    assert copy.exists() == (not policy)
    assert saved(archive)['original'] == 'present'


@pytest.mark.parametrize('problem', ['corrupt', 'offline', 'marker', 'after_intent', 'unmounted', 'identity'])
def test_uncertain_release_never_writes(archive, copied, monkeypatch, problem):
    worker, folder, engine, root, *_ = archive
    video, copy = copied
    original = video.read_bytes()
    marker = folder / '.odin-archive'
    if problem == 'corrupt':
        copy.write_bytes(b'x' * len(original))
    elif problem == 'offline':
        marker.unlink()
    elif problem == 'identity':
        video.rename(root / 'other.mp4')
        video.write_bytes(original)
    else:
        check = worker.storage.check_copy

        def swap(*args):
            if problem != 'after_intent' or saved(archive)['original'] == 'removing':
                if problem == 'unmounted':
                    folder.rename(folder.with_name('gone'))
                else:
                    marker.write_text('foreign')
            check(*args)
        monkeypatch.setattr(worker.storage, 'check_copy', swap)
    worker.run_once(engine, root)
    assert video.read_bytes() == original
    assert saved(archive)['original'] != 'removed'


def test_two_readers_finish_before_release(archive, copied, edit):
    from dataclasses import replace
    from modules.archives.timelapse_read_lease import admitted_response
    worker, _, engine, root, tid, *_ = archive
    video, copy = copied
    leases = [admitted_response(engine, root, tid, replace(edit[-1], purpose='read')) for _ in range(2)]
    try:
        for lease in leases:
            worker.run_once(engine, root)
            assert os.pread(lease.fd, 1000, 0) == copy.read_bytes()
            assert saved(archive)['original'] == 'present'
            lease.close()
            with engine.begin() as c:
                c.execute(worker.copies.update().values(next_attempt_at=None))
    finally:
        for lease in leases:
            lease.close()
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'removed'


def test_policy_restore_without_space(archive, copied, monkeypatch):
    from modules.archives import timelapse_original as original
    worker, _, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    restrict(engine, tid)
    usage = original.shutil.disk_usage(root)
    monkeypatch.setattr(original.shutil, 'disk_usage', lambda fd: usage._replace(free=0))
    worker.run_once(engine, root)
    assert copied[1].exists() and saved(archive)['phase'] == 'verified'
    assert 'not enough space' in saved(archive)['reason']
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).status_code == 404


@pytest.mark.parametrize('source', ['school', 'controlled'])
def test_retention(archive, copied, source, monkeypatch):
    worker, _, engine, root, tid, nonce, _, headers = archive
    worker.run_once(engine, root)
    if source == 'controlled':
        from modules.archives.controlled_retention import purge_due
        restrict(engine, tid)
        assert purge_due(engine, root) == 1
    else:
        from starlette.requests import Request
        from core.audit_actor import RequestAuditScope
        from modules.organizations import education_term_media as term
        monkeypatch.setattr(term, 'TIMELAPSE_ROOT', root)
        request = Request({'type': 'http', 'headers': [(b'authorization', headers['Authorization'].encode())],
                           'query_string': b'', 'odin.private.audit_actor_scope': RequestAuditScope(None)})
        with Session(engine) as db:
            principal = dict(db.execute(text("SELECT id,username,role,group_id FROM users WHERE id=3")).mappings().one(),
                             _auth_kind='bearer_jwt')
            retire = term.media_retirement(request, db, principal)
            db.rollback()
            retire({'id': tid, 'ownership_operation_id': nonce})
    assert saved(archive)['phase'] == 'delete_pending'
    worker.run_once(engine, root)
    assert not any(file.exists() for file in copied)


def test_recheck_and_corrupt_copy(archive, copied, edit):
    from dataclasses import replace
    from modules.archives.timelapse_facts_recheck import recheck_facts
    from tests.test_contracts.test_timelapse_restart_ctime import journal
    worker, _, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    with engine.begin() as db:
        db.execute(text('UPDATE users SET group_id=NULL WHERE id=3'))
    before = journal(engine)
    report = recheck_facts(engine, root, replace(edit[-1], purpose='read'), timelapse_ids=[tid])
    assert 'Bring this recording back' in report['results'][0]['reason']
    assert journal(engine) == before
    copied[1].write_bytes(b'x' * copied[1].stat().st_size)
    response = client.get(f'/timelapses/{tid}/stream', headers=headers)
    assert response.status_code == 503 and response.json()['detail']['code'] == 'timelapse_archive_changed'
    assert client.post(f'/timelapses/{tid}/restore', headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 202
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'restoring' and saved(archive)['reason']


def test_speed_and_trim_before_release_and_hung_share(archive, edit, monkeypatch):
    from core.timelapse_media_lock import acquire_media_guard
    from core.timelapse_recipes import make_recipe
    from modules.archives import timelapse_archive_read as reader
    from tests.test_contracts.test_timelapse_edit_publication import run
    worker, _, engine, root, tid, nonce, client, headers = archive
    trim = run(edit)
    nonce = trim['result_nonce']
    speed = run(edit, identifier='b'*32, nonce=nonce, recipe=make_recipe('speed', multiplier=.5))
    other = speed['result_tid']
    worker.run_once(engine, root)
    worker.run_once(engine, root)
    updated = (*archive[:5], nonce, client, headers)
    enable(updated)
    worker.run_once(engine, root)
    assert saved(updated)['original'] == 'removed'
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).content.startswith(b'synthetic')
    start, resume = threading.Event(), threading.Event()
    with monkeypatch.context() as patch:
        def stuck(*args):
            start.set()
            resume.wait(5)
            raise OSError()
        patch.setattr(reader, 'TIMEOUT', .3)
        patch.setattr(worker.storage, 'open_copy', stuck)
        result = []
        waiting = threading.Thread(target=lambda: result.append(client.get(f'/timelapses/{tid}/stream', headers=headers)))
        deadline = time.monotonic() + 2
        waiting.start()
        try:
            assert start.wait(2)
            with acquire_media_guard(root, tid):
                pass
            assert client.get(f'/timelapses/{other}/stream', headers=headers).content.startswith(b'synthetic')
            waiting.join(max(0, deadline - time.monotonic()))
            assert not waiting.is_alive() and time.monotonic() < deadline
            assert result[0].status_code == 503 and result[0].headers['X-Archive-Error'] == 'offline'
        finally:
            resume.set()
    def mutate(target, version, action):
        path = f'/timelapses/{target}'
        match = {**headers, 'If-Match': f'"{version}"'}
        if action == 'delete':
            return client.delete(path, headers=match)
        return client.post(path + '/' + action, headers=match,
                           json={'end_seconds': .09, 'operation_id': f'{target:032x}'})
    assert mutate(tid, nonce, 'restore').status_code == 202
    worker.run_once(engine, root)
    for target, version in [(other, speed['result_nonce']), (tid, nonce)]:
        edited = mutate(target, version, 'trim')
        assert edited.status_code == 200, edited.text
        assert mutate(target, edited.json()['result_nonce'], 'delete').status_code == 204


def test_not_sparse_restores_at_once(archive, copied, monkeypatch):
    worker, _, engine, root, tid, nonce, client, headers = archive
    video, copy = copied
    original = os.ftruncate

    def allocate(fd, size):
        original(fd, size)
        if size:
            os.pwrite(fd, bytes(size), 0)
    monkeypatch.setattr(os, 'ftruncate', allocate)
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'present'
    assert 'cannot free' in saved(archive)['reason']
    with Session(engine) as db:
        db.execute(worker.copies.update().values(original_changed_at=None))
        assert worker.removal_plan(db) is None
        assert worker.status(db, root)['removal_paused'] is True
        worker.configure(db, root, True, 0, remove_original=True)
        db.commit()
        status = worker.status(db, root)
        assert not status['removal_paused'] and not status['reasons']
    assert video.read_bytes() == copy.read_bytes()
    assert client.delete(f'/timelapses/{tid}', headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 204


@pytest.mark.parametrize('problem', ['truncated', 'different', 'swapped', 'busy'])
def test_only_a_recognized_interruption_can_resume(archive, copied, problem):
    worker, _, engine, root, tid, nonce, client, headers = archive
    video, copy = copied
    with engine.begin() as db:
        db.execute(worker.copies.update().values(original='removing'))
    if problem == 'swapped':
        video.rename(root / 'old')
        video.write_bytes(bytes(copy.stat().st_size))
    elif problem == 'different':
        video.write_bytes(b'changed')
    else:
        video.write_bytes(bytes(2))
    before = video.read_bytes()
    if problem == 'busy':
        response = client.delete(f'/timelapses/{tid}', headers={**headers, 'If-Match': f'"{nonce}"'})
        assert response.status_code == 503 and 'writer_active' in response.text
        assert client.get(f'/timelapses/{tid}/stream', headers=headers).content == copy.read_bytes()
    worker.run_once(engine, root)
    if problem in ('swapped', 'different'):
        assert saved(archive)['original'] == 'removing' and video.read_bytes() == before
    else:
        assert saved(archive)['original'] == 'removed' and video.read_bytes() == bytes(copy.stat().st_size)


def test_archive_setting_and_read_only_inventory(archive, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.system import routes_timelapse_frames as routes

    worker, folder, engine, root, *_ = archive
    worker.run_once(engine, root)
    copy, = folder.glob('*/*.mp4')
    extra = copy.with_name('unrelated.mp4')
    extra.write_bytes(b'keep')
    principal = {'role': 'admin', 'group_id': 1}

    def session():
        with Session(engine) as db:
            yield db
    monkeypatch.setattr(routes, 'TIMELAPSE_ROOT', root)
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = lambda: principal
    path = '/config/timelapse-archive'
    body = {'enabled': True, 'days': 0, 'remove_original': True}
    with TestClient(app) as client:
        assert client.get(path + '/unlisted').status_code == 403
        assert client.put(path, json=body).status_code == 403
        principal['group_id'] = None
        assert client.get(path).json()['remove_original'] is False
        assert client.put(path, json={**body, 'remove_original': 1}).status_code == 422
        assert client.put(path, json=body).json()['remove_original'] is True
        assert client.get(path + '/unlisted').json() == {'count': 1, 'files': [str(extra.relative_to(folder))]}
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'present'  # Under 24 hours.
    with engine.connect() as db:
        assert any('remove_original' in str(value) for value in db.scalars(text(
            "SELECT details FROM audit_logs WHERE action='config.updated'")))
    assert extra.read_bytes() == b'keep'


def test_archive_read_reauthorizes_and_restore_needs_edit(archive, copied, monkeypatch):
    worker, _, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    original = worker.storage.open_copy

    def revoke(*args):
        result = original(*args)
        with engine.begin() as db:
            db.execute(text("UPDATE users SET is_active=FALSE WHERE id=3"))
        return result
    monkeypatch.setattr(worker.storage, 'open_copy', revoke)
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).status_code == 503
    with engine.begin() as db:
        db.execute(text("UPDATE users SET is_active=TRUE, role='viewer' WHERE id=3"))
    assert client.post(f'/timelapses/{tid}/restore', headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 403
    assert saved(archive)['original'] == 'removed'


def test_disabled_before_release_keeps_primary(archive, copied):
    worker, _, engine, root, *_ = archive
    with Session(engine) as db:
        worker.configure(db, root, True, 0, remove_original=False)
        db.commit()
    worker.run_once(engine, root)
    assert copied[0].read_bytes() == copied[1].read_bytes() and saved(archive)['original'] == 'present'


def test_missing_primary_after_restore_keeps_copy_and_reports_it(archive, copied):
    worker, _, engine, root, tid, _, client, headers = archive
    video, copy = copied
    video.unlink()
    with engine.begin() as db:
        worker.journal.after_restore(db)
    worker.run_once(engine, root)
    assert copy.exists()
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).status_code == 404
    with Session(engine) as db:
        assert any('missing' in reason for reason in worker.status(db, root)['reasons'])
    restrict(engine, tid)
    worker._next_review.clear()
    worker.run_once(engine, root)
    assert copy.exists()


def test_pending_cleanup_from_old_backup_cannot_delete_the_only_copy(archive, copied):
    worker, _, engine, root, tid, *_ = archive
    worker.run_once(engine, root)
    with engine.begin() as db:
        db.execute(worker.copies.update().values(phase='delete_pending', original='present'))
        worker.journal.after_restore(db)
    restrict(engine, tid)
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'removed' and copied[1].exists()
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'present' and copied[0].read_bytes() == copied[1].read_bytes()
    copied[0].write_bytes(b'changed')
    worker.run_once(engine, root)
    assert copied[1].exists()


def test_archive_id_reuse_cannot_play_the_previous_version(archive, copied, encoder, monkeypatch):
    worker, _, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    match = {**headers, 'If-Match': f'"{nonce}"'}
    assert client.delete(f'/timelapses/{tid}', headers=match).status_code == 204
    from tests.test_contracts.test_timelapse_encoder_publication import seed_frames
    writer = encoder[0]
    with Session(engine) as db:
        db.execute(text("UPDATE jobs SET status='printing' WHERE id=444"))
        if engine.dialect.name == 'postgresql':
            db.execute(text("SELECT setval(pg_get_serial_sequence('timelapses','id'),:tid,false)"), {'tid': tid})
        ticket = writer.get_or_create_timelapse(db, 77, 444, return_ticket=True)
        assert ticket.timelapse_id == tid
        seed_frames(writer, tid, root, ticket.nonce)
        db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
        db.commit()
    monkeypatch.setattr(encoder[4], 'complete_media_transport', video_codec(b'replacement'))
    assert writer.encode_timelapse(tid, printer_id=77, nonce=ticket.nonce, job_id=444)
    path = f'/timelapses/{tid}/stream'
    assert client.get(path, headers=headers).content == b'replacement'
    assert client.get(path, params={'version': match['If-Match']}, headers=headers).status_code == 412
    assert client.post(f'/timelapses/{tid}/restore', headers=match).status_code == 412
    assert 'archived_at' not in client.get('/timelapses', headers=headers).json()['timelapses'][0]


def test_restore_mount_failure_still_saves_the_recording(archive, copied, monkeypatch):
    worker, folder, engine, root, tid, *_ = archive
    worker.run_once(engine, root)
    restrict(engine, tid)
    marker = folder / '.odin-archive'
    original = worker.storage.check_copy
    with monkeypatch.context() as patch:
        def unplug(*args):
            if saved(archive)['original'] == 'restoring' and marker.exists():
                marker.rename(folder / 'hidden')
            original(*args)
        patch.setattr(worker.storage, 'check_copy', unplug)
        worker.run_once(engine, root)
    row = saved(archive)
    assert row['original'] == 'present' and row['reason'] and row['verified_at'] is None
    (folder / 'hidden').rename(marker)
    assert copied[0].read_bytes() == copied[1].read_bytes()


def test_marker_loss_during_write_does_not_queue_deletion(archive, copied, monkeypatch):
    worker, folder, engine, root, tid, *_ = archive
    worker.run_once(engine, root)
    restrict(engine, tid)
    original = os.pwrite

    def unplug(*args):
        result = original(*args)
        (folder / '.odin-archive').unlink(missing_ok=True)
        return result
    monkeypatch.setattr(os, 'pwrite', unplug)
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'present' and saved(archive)['phase'] != 'delete_pending'
    assert copied[0].read_bytes() == copied[1].read_bytes()


@pytest.mark.parametrize('when', ['after_intent', 'after_truncate'])
@pytest.mark.parametrize('loss', ['name', 'marker'])
def test_release_loses_archive_name(archive, copied, monkeypatch, when, loss):
    worker, folder, engine, root, *_ = archive
    video, copy = copied
    data, info = video.read_bytes(), video.stat()
    checked, truncate = worker.storage.check_copy, os.ftruncate
    changed = False
    truncated = False

    def lose():
        nonlocal changed
        changed = True
        if loss == 'name':
            replacement = folder / 'other'
            replacement.write_bytes(b'x' * len(data))
            replacement.replace(copy)
        else:
            (folder / '.odin-archive').unlink()

    def check(*args):
        checked(*args)
        if when == 'after_intent' and not changed and saved(archive)['original'] == 'removing':
            lose()

    def cut(fd, length):
        nonlocal truncated
        truncate(fd, length)
        if not length:
            truncated = True
            if when == 'after_truncate':
                lose()

    monkeypatch.setattr(worker.storage, 'check_copy', check)
    monkeypatch.setattr(os, 'ftruncate', cut)
    worker.run_once(engine, root)
    assert changed and video.read_bytes() == data
    assert video.stat().st_ino == info.st_ino and video.stat().st_mtime_ns == info.st_mtime_ns
    assert truncated == (when == 'after_truncate')
    assert saved(archive)['original'] == 'present'


@pytest.mark.parametrize('failure', ['source', 'database', 'sync'])
def test_release_live_failure(archive, copied, monkeypatch, failure):
    from modules.archives import timelapse_facts_recheck as facts
    worker, _, engine, root, *_ = archive
    video, copy = copied
    data = video.read_bytes()
    sync = os.fsync
    fired = False

    def fault(fd):
        nonlocal fired
        sync(fd)
        if not fired and os.fstat(fd).st_ino == video.stat().st_ino:
            fired = True
            if failure == 'source':
                copy.write_bytes(b'x' * len(data))
            if failure == 'sync':
                raise OSError()

    monkeypatch.setattr(os, 'fsync', fault)
    if failure == 'database':
        def fail(*args):
            raise RuntimeError()
        monkeypatch.setattr(facts, 'log_audit', fail)
    worker.run_once(engine, root)
    row = saved(archive)
    assert fired
    if failure == 'source':
        assert row['original'] == 'removing'
        assert row['reason'] == 'The archive copy changed while the original was being removed.'
    else:
        assert video.read_bytes() == data
        assert row['original'] == ('restoring' if failure == 'database' else 'present')
        assert row['reason']


@pytest.mark.parametrize('play', [False, True])
@pytest.mark.parametrize('loss', ['missing', 'changed'])
@pytest.mark.parametrize('original', ['present', 'removing', 'removed', 'restoring'])
def test_restored_receipt_with_intact_primary(archive, copied, edit, play, loss, original):
    from modules.archives.timelapse_original import bring_back
    worker, _, engine, root, tid, nonce, client, headers = archive
    video, copy = copied
    data = video.read_bytes()
    worker.run_once(engine, root)
    old = dict(saved(archive), original=original)
    bring_back(engine, root, tid, edit[-1], nonce)
    worker.run_once(engine, root)
    assert video.read_bytes() == data
    if loss == 'missing':
        copy.unlink()
    else:
        copy.write_bytes(b'x' * len(data))
    with engine.begin() as db:
        db.execute(worker.copies.update().values(**old))
        worker.journal.after_restore(db)
    if play:
        response = client.get(f'/timelapses/{tid}/stream', headers=headers)
        assert response.status_code == 200 and response.content == data
        if original == 'present':
            # Local playback leaves the share check for the worker.
            assert saved(archive)['reason'] == worker.journal.CHECKING
            worker.run_once(engine, root)
    else:
        worker.run_once(engine, root)
    row = saved(archive)
    assert row['original'] == 'present' and not row['reason'] and not row['verified_at']
    assert row['phase'] == 'claimed'


@pytest.mark.parametrize('stage', ['released', 'returned', 'cleaned', 'removed_then_cleaned'])
def test_restore_pre_release_database(archive, copied, edit, stage):
    import sqlite3
    from contextlib import closing
    from modules.archives.timelapse_original import bring_back
    worker, _, engine, root, tid, nonce, client, headers = archive
    if engine.dialect.name != 'sqlite':
        pytest.skip('Uses SQLite online backup')
    video, copy = copied
    data = video.read_bytes()
    with closing(sqlite3.connect(':memory:')) as backup:
        if stage == 'removed_then_cleaned':
            worker.run_once(engine, root)
        with engine.connect() as db:
            db.connection.driver_connection.backup(backup)
        if stage != 'removed_then_cleaned':
            worker.run_once(engine, root)
        if stage == 'returned':
            bring_back(engine, root, tid, edit[-1], nonce)
            worker.run_once(engine, root)
        if stage.endswith('cleaned'):
            restrict(engine, tid)
            worker.run_once(engine, root)
            worker.run_once(engine, root)
            assert not copy.exists()
        with engine.begin() as db:
            backup.backup(db.connection.driver_connection)
            worker.journal.after_restore(db)
            assert db.scalar(text("SELECT published_ctime_ns FROM timelapse_publications WHERE kind='encode'")) != video.stat().st_ctime_ns
    with Session(engine) as db:
        status = worker.status(db, root)
        assert status['failed'] == 0 and status['checking'] == 1 and not status['reasons']
    worker.run_once(engine, root)
    row = saved(archive)
    assert row['original'] == ('removed' if stage == 'released' else 'present')
    assert not row['reason'] and bool(row['verified_at']) == (not stage.endswith('cleaned'))
    with engine.connect() as db:
        assert db.scalar(text("SELECT published_ctime_ns FROM timelapse_publications WHERE kind='encode'")) == video.stat().st_ctime_ns
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).content == data


def test_release_hash_allows_playback(archive, edit, monkeypatch):
    from core.timelapse_media_lock import acquire_media_guard
    from core.timelapse_recipes import make_recipe
    from modules.archives import timelapse_original as original
    from tests.test_contracts.test_timelapse_edit_publication import run
    worker, _, engine, root, tid, _, client, headers = archive
    other = run(edit, recipe=make_recipe('speed', multiplier=.5))['result_tid']
    for _ in range(2):
        worker.run_once(engine, root)
    enable(archive)
    contents = original.contents
    played = []

    def during(*args):
        with acquire_media_guard(root, tid):
            pass
        for recording in (tid, other):
            played.append(client.get(f'/timelapses/{recording}/stream', headers=headers).status_code)
        return contents(*args)

    monkeypatch.setattr(original, 'contents', during)
    worker.run_once(engine, root)
    assert played == [200, 200, 200, 200]
    assert saved(archive)['original'] == 'removed'


def test_delayed_blocks_are_measured_outside_guard(archive, copied, monkeypatch):
    from core.timelapse_media_lock import acquire_media_guard
    from types import SimpleNamespace
    worker, _, engine, root, tid, *_ = archive
    info = copied[0].stat()
    fstat = os.fstat
    polls = []

    class Late(SimpleNamespace):
        def __getattr__(self, key):
            if key == 'st_blocks':
                with acquire_media_guard(root, tid):
                    polls.append(True)
                if len(polls) < 3:
                    return info.st_blocks
            return getattr(self.value, key)

    def delayed(fd):
        value = fstat(fd)
        return Late(value=value) if value.st_ino == info.st_ino and not value.st_blocks else value

    monkeypatch.setattr(os, 'fstat', delayed)
    worker.run_once(engine, root)
    assert len(polls) >= 3 and saved(archive)['original'] == 'removed'


@pytest.mark.parametrize('encoder', ['large'], indirect=True)
@pytest.mark.parametrize('route', ['stream', 'download'])
def test_response_keeps_lock_through_last_chunk(archive, copied, route, monkeypatch):
    from core.timelapse_fd_response import AdmittedFDResponse
    worker, _, engine, root, tid, _, client, headers = archive
    data = copied[0].read_bytes()
    send_response = AdmittedFDResponse.__call__
    sizes = []

    async def intercept(response, scope, receive, send):
        async def check(message):
            if message.get('body'):
                sizes.append(len(message['body']))
                with engine.begin() as db:
                    db.execute(worker.copies.update().values(next_attempt_at=None))
                worker.run_once(engine, root)
                assert saved(archive)['original'] == 'present'
            await send(message)
        await send_response(response, scope, receive, check)

    monkeypatch.setattr(AdmittedFDResponse, '__call__', intercept)
    response = client.get(f'/timelapses/{tid}/{route}', headers=headers)
    assert response.status_code == 200 and response.content == data and len(sizes) > 2
    with engine.begin() as db:
        db.execute(worker.copies.update().values(next_attempt_at=None))
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'removed'


@pytest.mark.parametrize('encoder', ['large'], indirect=True)
@pytest.mark.parametrize('chunk', [1, 2, 3])
def test_worker_restore_retries_partial_write(archive, copied, monkeypatch, chunk):
    worker, _, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    path = f'/timelapses/{tid}/restore'
    assert client.post(path, headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 202
    write, calls = os.pwrite, []

    def fail(fd, data, offset):
        calls.append(offset)
        if len(calls) == chunk:
            write(fd, data[:3], offset)
            raise OSError()
        return write(fd, data, offset)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'pwrite', fail)
        worker.run_once(engine, root)
    row = saved(archive)
    assert len(calls) == chunk and row['original'] == 'restoring' and row['reason']
    item = client.get('/timelapses', headers=headers).json()['timelapses'][0]
    assert item['original'] == 'restoring' and item['archive_reason'] == row['reason']
    with engine.begin() as db:
        db.execute(worker.copies.update().values(next_attempt_at=None))
    worker.run_once(engine, root)
    assert copied[0].read_bytes() == copied[1].read_bytes() and saved(archive)['original'] == 'present'


def test_restore_preflight_space_and_missing_copy(archive, copied, monkeypatch):
    from modules.archives import timelapse_original as original
    worker, _, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    match = {**headers, 'If-Match': f'"{nonce}"'}
    usage = original.shutil.disk_usage(root)
    with monkeypatch.context() as patch:
        patch.setattr(original.shutil, 'disk_usage', lambda path: usage._replace(free=0))
        response = client.post(f'/timelapses/{tid}/restore', headers=match)
        assert response.status_code == 409 and 'not enough space' in response.text
    copied[1].unlink()
    assert client.post(f'/timelapses/{tid}/restore', headers=match).status_code == 503
    assert saved(archive)['original'] == 'removed'


@pytest.mark.parametrize('encoder', ['large'], indirect=True)
def test_progress_shared_hash_and_remote_pool(archive, copied, monkeypatch):
    from modules.archives import timelapse_archive_read as reader
    worker, folder, engine, root, tid, _, client, headers = archive
    worker.run_once(engine, root)
    monkeypatch.setattr(reader, 'time_ns', lambda: time.time_ns() + 3_000_000_000)
    path = f'/timelapses/{tid}/stream'
    original, reads = os.pread, []
    started = threading.Event()

    def slow(fd, size, position):
        if os.fstat(fd).st_ino == copied[1].stat().st_ino:
            reads.append((position, threading.current_thread().name))
            started.set()
            time.sleep(.12)
        return original(fd, size, position)

    monkeypatch.setattr(os, 'pread', slow)
    monkeypatch.setattr(reader, 'TIMEOUT', .25)
    results = []
    first = threading.Thread(target=lambda: results.append(client.head(path, headers=headers)))
    first.start()
    try:
        assert started.wait(2)
        results.append(client.head(path, headers=headers))
    finally:
        first.join(3)
    assert [response.status_code for response in results] == [200, 200]
    assert len(reads) == 3
    assert client.get(path, headers={**headers, 'Range': 'bytes=1-3'}).status_code == 206
    assert len(reads) == 4 and reads[-1][1].startswith('archive-chunk')
    copy = copied[1]
    old = copy.stat()
    copy.write_bytes(b'x' * old.st_size)
    os.utime(copy, ns=(old.st_atime_ns, old.st_mtime_ns))
    response = client.head(path, headers=headers)
    assert response.status_code == 503 and response.headers['X-Archive-Error'] == 'changed'
    (folder / '.odin-archive').unlink()
    response = client.head(path, headers=headers)
    assert response.status_code == 503 and response.headers['X-Archive-Error'] == 'offline'


def test_request_limit_allows_background_verification(archive, copied, monkeypatch):
    from modules.archives import timelapse_archive_read as reader
    from core.timelapse_request_budget import VerificationBudget
    worker, _, engine, root, tid, _, client, headers = archive
    worker.run_once(engine, root)
    monkeypatch.setattr(reader, 'time_ns', lambda: time.time_ns() + 3_000_000_000)
    budget = VerificationBudget()
    path = f'/timelapses/{tid}/stream'
    original, reads = os.pread, []
    done = threading.Event()

    def slow(*args):
        reads.append(1)
        time.sleep(.4)
        done.set()
        return original(*args)

    monkeypatch.setattr(os, 'pread', slow)
    monkeypatch.setattr(reader, 'VerificationBudget', lambda: budget)
    budget.deadline = time.monotonic() + .15
    response = client.get(path, headers=headers)
    assert response.status_code == 503 and response.headers['X-Archive-Error'] == 'slow'
    assert 'taking too long' in response.text and done.wait(2)
    budget.deadline = time.monotonic() + 3
    assert client.head(path, headers=headers).status_code == 200 and len(reads) == 1


def test_remote_ctime_checked_around_chunk(archive, copied, monkeypatch):
    from core.timelapse_fd_response import AdmittedFDResponse
    copy = copied[1]
    fd = os.open(copy, os.O_RDONLY)
    response = AdmittedFDResponse(fd, size=copy.stat().st_size, remote=os.fstat(fd))
    read = os.pread

    def change(*args):
        data = read(*args)
        copy.chmod(0o400)
        return data

    monkeypatch.setattr(os, 'pread', change)
    try:
        with pytest.raises(RuntimeError, match='changed'):
            response._chunk(fd, 1, 0)
    finally:
        response.close()


def test_queued_restore_still_proves_the_hole(archive, copied):
    worker, _, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    path = f'/timelapses/{tid}/restore'
    response = client.post(path, headers={**headers, 'If-Match': f'"{nonce}"'})
    assert response.status_code == 202
    video, copy = copied
    old = video.stat()
    video.write_bytes(b'x' * old.st_size)
    os.utime(video, ns=(old.st_atime_ns, old.st_mtime_ns))
    for _ in range(2):
        worker.run_once(engine, root)
        with engine.begin() as db:
            db.execute(worker.copies.update().values(next_attempt_at=None))
        assert video.read_bytes() == b'x' * old.st_size
        assert copy.exists() and saved(archive)['reason']


def test_queued_restore_reports_mount_loss(archive, copied):
    worker, folder, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    response = client.post(f'/timelapses/{tid}/restore', headers={**headers, 'If-Match': f'"{nonce}"'})
    assert response.status_code == 202
    (folder / '.odin-archive').unlink()
    worker.run_once(engine, root)
    item = client.get('/timelapses', headers=headers).json()['timelapses'][0]
    assert 'offline' in item['archive_reason'] and item['original'] == 'restoring'


def test_settings_share_probe_bounded(unconfigured, monkeypatch):
    from modules.archives import timelapse_archive_read as reader
    worker, _, engine, root, *_ = unconfigured
    resume = threading.Event()
    monkeypatch.setattr(reader, 'TIMEOUT', .1)
    monkeypatch.setattr(worker.storage, 'probe', lambda *a, **kw: resume.wait(2))
    with Session(engine) as db:
        try:
            started = time.monotonic()
            with pytest.raises(worker.storage.ArchiveError):
                worker.configure(db, root, True, 0, same_disk=True)
            assert time.monotonic() - started < 1
        finally:
            resume.set()


def test_primary_hash_does_not_hold_media_guard(archive, copied, monkeypatch):
    from core.timelapse_media_lock import acquire_media_guard
    worker, _, engine, root, tid, _, client, headers = archive
    read = os.pread
    checked = []

    def observe(fd, length, offset):
        if os.fstat(fd).st_ino == copied[0].stat().st_ino:
            with acquire_media_guard(root, tid):
                checked.append(offset)
        return read(fd, length, offset)

    monkeypatch.setattr(os, 'pread', observe)
    response = client.head(f'/timelapses/{tid}/stream', headers=headers)
    assert response.status_code == 200 and checked == [0]


def test_release_lost_commit_reply_reconciles_both_facts(archive, copied, monkeypatch):
    worker, _, engine, root, *_ = archive
    commit = Session.commit
    lost = []

    def fail_after_commit(db):
        commit(db)
        if not lost and saved(archive)['original'] == 'removed':
            lost.append(True)
            raise RuntimeError('commit reply lost')

    monkeypatch.setattr(Session, 'commit', fail_after_commit)
    worker.run_once(engine, root)
    assert lost and copied[0].read_bytes() == copied[1].read_bytes()
    assert saved(archive)['original'] == 'present'
    with engine.connect() as db:
        assert db.scalar(text("SELECT published_ctime_ns FROM timelapse_publications WHERE kind='encode'")) == copied[0].stat().st_ctime_ns


def test_cache_expires_and_evicts(archive, copied, monkeypatch):
    from collections import OrderedDict
    from modules.archives import timelapse_archive_read as reader
    worker, _, engine, root, tid, _, client, headers = archive
    worker.run_once(engine, root)
    monkeypatch.setattr(reader, 'time_ns', lambda: time.time_ns() + 3_000_000_000)
    clock = [time.monotonic()]
    reads = []
    original = worker.storage.hash_copy

    def count(*args):
        reads.append(True)
        return original(*args)

    monkeypatch.setattr(reader, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(reader, 'VerificationBudget', lambda: type('Budget', (), {'deadline': clock[0] + 60}))
    monkeypatch.setattr(reader, '_cache', OrderedDict((n, None) for n in range(256)))
    monkeypatch.setattr(worker.storage, 'hash_copy', count)
    for elapsed, expected in [(0, 1), (599, 1), (1, 2)]:
        clock[0] += elapsed
        response = client.head(f'/timelapses/{tid}/stream', headers=headers)
        assert response.status_code == 200 and len(reads) == expected
        assert len(reader._cache) == 256 and 0 not in reader._cache


def test_restore_reauthorizes_after_preflight(archive, copied, monkeypatch):
    worker, _, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    inspect = worker.storage.inspect_copy

    def revoke(*args):
        inspect(*args)
        with engine.begin() as db:
            db.execute(text("UPDATE users SET is_active=FALSE WHERE id=3"))

    monkeypatch.setattr(worker.storage, 'inspect_copy', revoke)
    result = client.post(f'/timelapses/{tid}/restore', headers={**headers, 'If-Match': f'"{nonce}"'})
    assert result.status_code == 503 and saved(archive)['original'] == 'removed'
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='timelapse.archive_restoring'")) == 0


def test_live_rollback_keeps_unlinked_copy_through_transient_write_error(archive, copied, monkeypatch):
    worker, _, engine, root, *_ = archive
    video, copy = copied
    data = video.read_bytes()
    truncate, write = os.ftruncate, os.pwrite
    attempts = []

    def cut(fd, size):
        truncate(fd, size)
        if not size:
            copy.unlink()

    def interrupted(fd, block, offset):
        attempts.append(offset)
        if len(attempts) == 1:
            write(fd, block[:3], offset)
            raise OSError()
        return write(fd, block, offset)

    monkeypatch.setattr(os, 'ftruncate', cut)
    monkeypatch.setattr(os, 'pwrite', interrupted)
    worker.run_once(engine, root)
    assert attempts == [0, 0] and not copy.exists()
    assert video.read_bytes() == data and saved(archive)['original'] == 'present'


@pytest.mark.parametrize('loss', ['name', 'marker'])
@pytest.mark.parametrize('state', ['removing', 'restoring'])
def test_archive_lost_while_resuming_is_written_back(archive, copied, monkeypatch, state, loss):
    """The original is already empty, so the open descriptor can be the last copy."""
    worker, folder, engine, root, *_ = archive
    video, copy = copied
    data = video.read_bytes()
    worker.run_once(engine, root)
    assert video.read_bytes() == bytes(len(data))
    with engine.begin() as c:
        c.execute(worker.copies.update().values(
            original=state, original_changed_at=worker.now() if state == 'restoring' else None))
    checked, calls = worker.storage.check_copy, []

    def check(*args):
        checked(*args)
        calls.append(1)
        if len(calls) == 1:  # open_copy has verified it; the transition has not started.
            if loss == 'name':
                replacement = folder / 'other'
                replacement.write_bytes(b'x' * len(data))
                replacement.replace(copy)
            else:
                (folder / '.odin-archive').unlink()

    monkeypatch.setattr(worker.storage, 'check_copy', check)
    worker.run_once(engine, root)
    row = saved(archive)
    assert video.read_bytes() == data
    assert row['original'] == 'present' and row['reason'] and row['verified_at'] is None


@pytest.mark.parametrize('state', ['removing', 'restoring'])
@pytest.mark.parametrize('loss', ['missing', 'changed', 'offline', 'damaged_primary', 'missing_both'])
def test_uncommitted_rollback(archive, copied, state, loss):
    worker, folder, engine, root, tid, _, client, headers = archive
    video, copy = copied
    data, info = video.read_bytes(), video.stat()
    with engine.begin() as db:
        db.execute(worker.copies.update().values(original=state, original_changed_at=worker.now()))
    video.write_bytes(b'x' * len(data) if loss == 'damaged_primary' else data)
    os.utime(video, ns=(info.st_atime_ns, info.st_mtime_ns))
    if loss == 'missing_both':
        video.unlink()
    if loss == 'offline':
        (folder / '.odin-archive').unlink()
    elif loss == 'changed':
        copy.write_bytes(b'x' * len(data))
    else:
        copy.unlink()
    if state == 'restoring':
        response = client.get(f'/timelapses/{tid}/stream', headers=headers)
        if loss in ('missing', 'changed'):
            assert response.status_code == 200 and response.content == data
        else:
            assert response.status_code == 503
    worker.run_once(engine, root)
    row = saved(archive)
    if loss in ('offline', 'damaged_primary', 'missing_both'):
        assert row['original'] == state and row['verified_at']
        if loss != 'offline':
            assert 'archive copy' in row['reason'] and 'missing' in row['reason']
    else:
        assert row['original'] == 'present' and row['phase'] == 'failed'
        assert not row['verified_at'] and 'archive copy' in row['reason']
        assert video.read_bytes() == data


@pytest.mark.parametrize('timed', [True, False])
@pytest.mark.parametrize('policy', [False, True])
def test_already_restored_after_lost_reply(archive, copied, edit, monkeypatch, policy, timed):
    from modules.archives import timelapse_original as original
    worker, _, engine, root, tid, nonce, *_ = archive
    video, copy = copied
    worker.run_once(engine, root)
    info = video.stat()
    video.write_bytes(copy.read_bytes())
    if timed:  # Otherwise the process stopped before it set the time.
        os.utime(video, ns=(info.st_atime_ns, info.st_mtime_ns))
    if policy:
        restrict(engine, tid)
    else:
        original.bring_back(engine, root, tid, edit[-1], nonce)
    monkeypatch.setattr(original, 'write_back', lambda *args: pytest.fail('rewrote an intact original'))
    worker.run_once(engine, root)
    assert saved(archive)['original'] == 'present' and video.stat().st_mtime_ns == info.st_mtime_ns
    with engine.connect() as db:
        assert db.scalar(text("SELECT published_ctime_ns FROM timelapse_publications WHERE kind='encode'")) == video.stat().st_ctime_ns


@pytest.mark.parametrize('failure', ['guard', 'reader', 'io', 'truncate', 'missing'])
def test_release_before_first_write(archive, copied, monkeypatch, failure):
    from modules.archives import timelapse_original as original
    from core.timelapse_media_lock import MediaGuardTimeout
    worker, _, engine, root, *_ = archive
    video, copy = copied
    verified = saved(archive)['verified_at']
    guard, check = original.acquire_media_guard, worker.storage.check_copy
    triggered = []

    def busy(*args):
        if failure == 'guard' and not triggered and saved(archive)['original'] == 'removing':
            triggered.append(True)
            raise MediaGuardTimeout
        return guard(*args)

    def fault(*args):
        if not triggered and saved(archive)['original'] == 'removing':
            if failure == 'io':
                triggered.append(True)
                raise OSError()
            if failure == 'missing':
                triggered.append(True)
                copy.unlink()
        check(*args)

    if failure == 'truncate':
        def fail(fd, size):
            triggered.append(True)
            raise OSError()
        monkeypatch.setattr(os, 'ftruncate', fail)
    if failure == 'reader':
        with engine.begin() as db:
            db.execute(worker.copies.update().values(original='removing'))
        flock = original.fcntl.flock

        def locked(fd, flags):
            if flags & original.fcntl.LOCK_EX and os.fstat(fd).st_ino == video.stat().st_ino:
                triggered.append(True)
                raise BlockingIOError
            flock(fd, flags)
        monkeypatch.setattr(original.fcntl, 'flock', locked)
    monkeypatch.setattr(original, 'acquire_media_guard', busy)
    monkeypatch.setattr(worker.storage, 'check_copy', fault)
    worker.run_once(engine, root)
    row = saved(archive)
    assert triggered and row['original'] == 'present'
    if failure == 'missing':
        assert row['phase'] == 'failed' and row['verified_at'] is None
    else:
        assert row['phase'] == 'verified' and row['verified_at'] == verified
        assert row['next_attempt_at'] > worker.now() and video.read_bytes() == copy.read_bytes()


@pytest.mark.parametrize('encoder', ['large'], indirect=True)
@pytest.mark.parametrize('allocated', [4096, 2500000])
def test_restart_empty_original_blocks(archive, copied, monkeypatch, allocated):
    from modules.archives import timelapse_original as original
    worker, _, engine, root, *_ = archive
    video, copy = copied
    worker.run_once(engine, root)
    with engine.begin() as db:
        db.execute(worker.copies.update().values(original='removing'))
    ino, fstat = video.stat().st_ino, os.fstat

    class Allocation:
        def __init__(self, value):
            self.value = value
            self.st_blocks = (allocated + 511) // 512

        def __getattr__(self, name):
            return getattr(self.value, name)

    def measured(fd):
        value = fstat(fd)
        return Allocation(value) if value.st_ino == ino else value

    monkeypatch.setattr(os, 'fstat', measured)
    monkeypatch.setattr(original, 'BLOCK_WAIT', 0)
    worker.run_once(engine, root)
    if allocated == 4096:
        assert saved(archive)['original'] == 'removed'
    else:
        assert saved(archive)['reason'] == original.UNSUPPORTED and video.read_bytes() == copy.read_bytes()


@pytest.mark.parametrize('kind', ['pending', 'retry', 'ordinary'])
def test_local_first_restore_check(archive, copied, monkeypatch, kind):
    from modules.archives import timelapse_original as original
    worker, _, engine, root, tid, _, client, headers = archive
    video, copy = copied
    with engine.begin() as db:
        if kind == 'ordinary':
            db.execute(worker.copies.update().values(phase='claimed', verified_at=None, reason='The archive is full.'))
        else:
            worker.journal.after_restore(db)
            if kind == 'retry':
                db.execute(worker.copies.update().values(reason='Could not verify the recording.', attempts=1))
    calls = []
    open_copy = worker.storage.open_copy

    def observe(*args):
        calls.append('open')
        return open_copy(*args)

    monkeypatch.setattr(worker.storage, 'open_copy', observe)
    monkeypatch.setattr(original, 'transition', lambda *a, **kw: calls.append(kw['action']))
    copy.unlink()
    path = f'/timelapses/{tid}/stream'
    assert client.get(path, headers=headers).content == video.read_bytes()
    assert calls == []
    video.write_bytes(bytes(video.stat().st_size))
    assert client.get(path, headers=headers).status_code == 503
    assert calls == ([] if kind == 'ordinary' else ['open', 'check'])


@pytest.mark.parametrize('stamp', ['mtime', 'ctime'])
def test_recent_archive_skips_cache(archive, copied, monkeypatch, stamp):
    from modules.archives import timelapse_archive_read as reader
    worker, _, engine, root, tid, _, client, headers = archive
    worker.run_once(engine, root)
    copy = copied[1]
    now = time.time_ns()
    os.utime(copy, ns=(now, now + (3 if stamp == 'mtime' else -3) * 10**9))
    monkeypatch.setattr(reader, 'time_ns', lambda: now + (4 if stamp == 'mtime' else 1) * 10**9)
    reads = []
    original = worker.storage.hash_copy

    def count(*args):
        reads.append(True)
        return original(*args)

    monkeypatch.setattr(worker.storage, 'hash_copy', count)
    for _ in range(2):
        assert client.head(f'/timelapses/{tid}/stream', headers=headers).status_code == 200
    assert len(reads) == 2


@pytest.mark.parametrize('recent', [False, True])
def test_hash_waiters_leave_slots_for_other_recordings(archive, copied, monkeypatch, recent):
    from concurrent.futures import ThreadPoolExecutor
    from modules.archives import timelapse_archive_read as reader
    worker, folder, engine, root, *_ = archive
    row = dict(saved(archive))
    marker = (folder / '.odin-archive').read_text()
    other = dict(row, nonce='b' * 32)
    other['relative_name'] = row['relative_name'].replace(worker.storage.suffix(row), worker.storage.suffix(other))
    (folder / other['relative_name']).write_bytes(copied[1].read_bytes())
    started, release = threading.Event(), threading.Event()
    hashed, hash_copy = [], worker.storage.hash_copy

    def pause(fd, *args):
        if os.fstat(fd).st_ino == copied[1].stat().st_ino:
            hashed.append(True)
            started.set()
            release.wait(5)
        return hash_copy(fd, *args)

    def play(item):
        fd, _ = reader.verified_copy(root, marker, item)
        os.close(fd)

    now = time.time_ns()
    monkeypatch.setattr(reader, 'time_ns', lambda: now + (0 if recent else 10**10))
    monkeypatch.setattr(reader, 'SLOTS', threading.BoundedSemaphore(2))
    monkeypatch.setattr(worker.storage, 'hash_copy', pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(play, row)
        try:
            assert started.wait(2)
            second = pool.submit(play, row)
            time.sleep(.1)
            assert not second.done()
            play(other)
        finally:
            release.set()
        first.result(2)
        second.result(2)
    assert len(hashed) == 1 + recent  # A fresh file can change without changing its times.


@pytest.mark.parametrize('failure', ['database', 'plan'])
def test_offline_reason_only_for_folder_errors(archive, copied, monkeypatch, failure):
    worker, folder, engine, root, *_ = archive
    with engine.begin() as db:
        db.execute(worker.copies.update().values(original='restoring'))
    def fail(*args):
        raise RuntimeError('database unavailable')
    with monkeypatch.context() as patch:
        if failure == 'database':
            (folder / '.odin-archive').unlink()
            patch.setattr(engine, 'begin', fail)
        else:
            patch.setattr(worker, 'plan', fail)
        assert worker.run_once(engine, root) is False
    assert saved(archive)['reason'] is None


def test_check_missing_copy_with_hole(archive, copied):
    worker, _, engine, root, *_ = archive
    worker.run_once(engine, root)
    copied[1].unlink()
    with engine.begin() as db:
        worker.journal.after_restore(db)
    worker.run_once(engine, root)
    row = saved(archive)
    assert row['original'] == 'removed' and 'archive copy' in row['reason'] and 'missing' in row['reason']


def test_check_plays_verified_archive_for_hole(archive, copied):
    worker, _, engine, root, tid, _, client, headers = archive
    worker.run_once(engine, root)
    with engine.begin() as db:
        db.execute(worker.copies.update().values(original='present'))
        worker.journal.after_restore(db)
    response = client.get(f'/timelapses/{tid}/stream', headers=headers)
    assert response.status_code == 200 and response.content == copied[1].read_bytes()
    assert saved(archive)['reason'] == worker.journal.CHECKING
