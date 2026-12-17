"""Release, read, restore and retire a real published recording."""
import os
import threading
from datetime import timedelta
from importlib import import_module

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_timelapse_archive import (
    activated, archive, edit, encoder, frame_writer, native_engine, owned_postgres,
    owned_runtime, pg_engine, prepared_source, pytestmark, review_db, unconfigured,
)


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
    assert client.post(path + '/restore', headers=match).status_code == 200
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
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).status_code != 200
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
            if policy:
                worker.run_once(engine, root)
            else:
                bring_back(engine, root, tid, edit[-1], nonce)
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
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).status_code != 200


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
    assert client.post(f'/timelapses/{tid}/restore', headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 503
    assert saved(archive)['original'] == 'removed'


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
        waiting.start()
        try:
            assert start.wait(2)
            with acquire_media_guard(root, other):
                pass
            assert client.get(f'/timelapses/{other}/stream', headers=headers).content.startswith(b'synthetic')
            waiting.join(2)
            assert result[0].status_code == 503
        finally:
            resume.set()
    def mutate(target, version, action):
        path = f'/timelapses/{target}'
        match = {**headers, 'If-Match': f'"{version}"'}
        if action == 'delete':
            return client.delete(path, headers=match)
        return client.post(path + '/' + action, headers=match,
                           json={'end_seconds': .09, 'operation_id': f'{target:032x}'})
    assert mutate(tid, nonce, 'restore').status_code == 200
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
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).status_code != 200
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


def test_archive_id_reuse_cannot_play_the_previous_version(archive, copied):
    worker, _, engine, root, tid, nonce, client, headers = archive
    worker.run_once(engine, root)
    match = {**headers, 'If-Match': f'"{nonce}"'}
    assert client.delete(f'/timelapses/{tid}', headers=match).status_code == 204
    with engine.begin() as db:
        db.execute(text("INSERT INTO timelapses(id,printer_id,print_job_id,filename,status) "
                        "VALUES(:id,77,444,'new.mp4','ready')"), {'id': tid})
        from core.timelapse_ownership_schema import anchors
        owner = db.execute(anchors.select().where(anchors.c.operation_id == nonce)).mappings().one()
        db.execute(anchors.insert().values(**dict(owner, operation_id='new-owner', filename='new.mp4')))
        db.execute(text("UPDATE timelapses SET ownership_operation_id='new-owner' WHERE id=:id"), {'id': tid})
    assert client.get(f'/timelapses/{tid}/stream', headers=headers).status_code != 200
    assert client.post(f'/timelapses/{tid}/restore', headers=match).status_code != 200
    assert 'archived_at' not in client.get('/timelapses', headers=headers).json()['timelapses'][0]


def test_restore_mount_failure_preserves_only_copy(archive, copied, monkeypatch):
    worker, folder, engine, root, tid, *_ = archive
    worker.run_once(engine, root)
    restrict(engine, tid)
    marker = folder / '.odin-archive'
    original = worker.storage.check_copy
    with monkeypatch.context() as patch:
        def unplug(*args):
            if saved(archive)['original'] == 'restoring':
                marker.rename(folder / 'hidden')
            original(*args)
        patch.setattr(worker.storage, 'check_copy', unplug)
        worker.run_once(engine, root)
    row = saved(archive)
    assert row['original'] == 'restoring' and row['phase'] == 'verified' and copied[1].exists()
    with Session(engine) as db:
        status = worker.status(db, root)
        assert status['archive_only'] == status['failed'] == 1
    (folder / 'hidden').rename(marker)
    with engine.begin() as db:
        db.execute(worker.copies.update().values(next_attempt_at=None))
    worker.run_once(engine, root)
    assert copied[0].read_bytes() == copied[1].read_bytes()


def test_marker_loss_during_write_does_not_queue_deletion(archive, copied, monkeypatch):
    worker, folder, engine, root, tid, *_ = archive
    worker.run_once(engine, root)
    restrict(engine, tid)
    original = os.pwrite

    def unplug(*args):
        result = original(*args)
        (folder / '.odin-archive').unlink()
        return result
    monkeypatch.setattr(os, 'pwrite', unplug)
    worker.run_once(engine, root)
    assert saved(archive)['phase'] == 'verified' and copied[1].exists()
