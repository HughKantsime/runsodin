"""Real published descriptors, a separate local archive and the single capture worker."""
import threading

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_timelapse_device_renumber import (
    activated, edit, encoder, frame_writer, native_engine, owned_postgres, owned_runtime,
    pg_engine, prepared_source, pytestmark, review_db,
)


@pytest.fixture
def archive(activated, monkeypatch):
    from modules.archives import timelapse_archive as worker
    client, engine, root, tid, nonce, token = activated
    folder = root.with_name('archive')
    folder.mkdir()
    monkeypatch.setenv('ODIN_TIMELAPSE_ARCHIVE_DIR', str(folder))
    with Session(engine) as db:
        worker.configure(db, root, True, 0)
        db.commit()
    return worker, folder, engine, root, tid, nonce, client, {'Authorization': 'Bearer ' + token}


@pytest.mark.parametrize('damage', ['missing', 'foreign', 'unmounted'])
def test_marker_required_even_after_reenable(archive, damage):
    worker, folder, engine, root, *_ = archive
    marker = folder / '.odin-archive'
    if damage == 'unmounted':
        folder.rename(folder.with_name('unmounted'))
        folder.mkdir()
    elif damage == 'foreign':
        marker.write_text('b'*32)
    else:
        marker.unlink()
    worker.run_once(engine, root)
    with Session(engine) as db:
        assert worker.status(db, root)['folder'] == 'offline'
        with pytest.raises(ValueError):
            worker.configure(db, root, True, 0)
    assert not list(folder.glob('*/*.mp4'))
    assert marker.exists() == (damage == 'foreign')


def test_slow_copy_releases_guard_and_delete_does_not_wait(archive, monkeypatch):
    worker, folder, engine, root, tid, nonce, client, headers = archive
    started, resume = threading.Event(), threading.Event()
    original = worker.storage.copy_video

    def pause(*args, **kwargs):
        started.set()
        assert resume.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(worker.storage, 'copy_video', pause)
    thread = threading.Thread(target=worker.run_once, args=(engine, root), daemon=True)
    thread.start()
    try:
        assert started.wait(5)
        assert client.get(f'/timelapses/{tid}/stream', headers=headers).status_code == 200
        assert client.delete(f'/timelapses/{tid}', headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 204
    finally:
        resume.set()
        thread.join(5)
    assert not thread.is_alive()
    worker.run_once(engine, root)
    assert not list(folder.glob('*/*.mp4'))
    assert not list(folder.glob('*/*.part'))


def test_copy_badge_and_offline_delete(archive, monkeypatch):
    worker, folder, engine, root, tid, nonce, client, headers = archive
    video = next(root.glob('encode_*.mp4'))
    worker.run_once(engine, root)
    copy, = folder.glob('*/*.mp4')
    assert video.read_bytes() == copy.read_bytes()
    assert client.get('/timelapses', headers=headers).json()['timelapses'][0]['archived_at']
    with monkeypatch.context() as patch:
        patch.delenv(worker.storage.ENV)
        assert client.get('/timelapses', headers=headers).json()['timelapses'][0]['archived_at']
    marker = folder / '.odin-archive'
    marker.rename(folder / 'hidden')
    assert client.delete(f'/timelapses/{tid}', headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 204
    worker.run_once(engine, root)
    with Session(engine) as db:
        assert worker.status(db, root)['delete_pending'] == 1
    assert copy.exists()
    (folder / 'hidden').rename(marker)
    worker.run_once(engine, root)
    assert not copy.exists()


def test_setting_permission_audit_paths_and_defaults(review_db, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.system import routes_timelapse_frames as routes

    app = FastAPI()
    app.include_router(routes.router)
    principal = {'role': 'admin', 'group_id': 1}

    def session():
        with Session(review_db.get_bind()) as db:
            yield db

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = lambda: principal
    data = tmp_path / 'data'
    root = data / 'timelapses'
    root.mkdir(parents=True)
    alias = tmp_path / 'alias'
    alias.symlink_to(root)
    monkeypatch.setattr(routes, 'TIMELAPSE_ROOT', root)
    monkeypatch.setenv('ODIN_DATA_DIR', str(data))
    env = 'ODIN_TIMELAPSE_ARCHIVE_DIR'
    monkeypatch.delenv(env, raising=False)
    url = '/config/timelapse-archive'
    body = {'enabled': True, 'days': 0}
    with TestClient(app) as client:
        assert client.get(url).status_code == client.put(url, json=body).status_code == 403
        principal['group_id'] = None
        defaults = client.get(url).json()
        assert defaults['folder'] == 'not_set' and not defaults['enabled'] and defaults['days'] == 14
        for path in (tmp_path, data, root, alias, tmp_path / 'absent'):
            monkeypatch.setenv(env, str(path))
            assert client.put(url, json=body).status_code == 409
            assert not (path / '.odin-archive').exists()
        assert not (tmp_path / 'absent').exists()
        folder = tmp_path / 'outside'
        folder.mkdir()
        monkeypatch.setenv(env, str(folder))
        marker = folder / '.odin-archive'
        marker.write_text('x'*32)
        assert 'another installation' in client.put(url, json=body).json()['detail']
        marker.unlink()
        for invalid in ({'enabled': 1}, {'days': -1}, {'days': 3651}, {'days': '0'}, {'path': '/'}):
            assert client.put(url, json={**body, **invalid}).status_code == 422
        assert client.put(url, json=body).json()['enabled']
        assert client.get(url).json()['folder'] == 'ready'
        assert len(marker.read_text()) == 32
        with Session(review_db.get_bind()) as db:
            audit = db.execute(text("SELECT details FROM audit_logs WHERE action='config.updated'")).scalar_one()
            assert 'timelapse_archive' in str(audit) and marker.read_text() not in str(audit)


@pytest.mark.parametrize('kind', ['controlled', 'shared', 'shared_printer', 'education', 'term', 'attention', 'undigested', 'edit'])
def test_excluded_after_copy(archive, kind, edit, monkeypatch):
    from tests.test_contracts.test_controlled_parts_retention import mark
    from tests.test_contracts.test_timelapse_edit_publication import run
    worker, folder, engine, root, tid, nonce, *_ = archive
    worker.run_once(engine, root)
    copy, = folder.glob('*/*.mp4')
    if kind == 'controlled':
        mark(engine, tid)
    elif kind == 'edit':
        def interrupt(*args, **kwargs):
            raise RuntimeError('interrupted edit')
        monkeypatch.setattr(edit[0].EditJournal, 'advance', interrupt)
        with pytest.raises(RuntimeError):
            run(edit)
    else:
        changes = {
            'shared': "UPDATE timelapse_ownership_anchors SET owner_state='shared', owner_org_id=NULL, capture_printer_shared=TRUE WHERE operation_id=:nonce",
            'shared_printer': "UPDATE timelapse_ownership_anchors SET capture_printer_shared=TRUE WHERE operation_id=:nonce",
            'education': "UPDATE timelapse_ownership_anchors SET education_submission_id=14 WHERE operation_id=:nonce",
            'term': "INSERT INTO print_jobs(id,printer_id,scheduled_job_id,started_at) VALUES(444,9,13,CURRENT_TIMESTAMP)",
            'attention': """INSERT INTO timelapse_leftovers(id,timelapse_id,version_nonce,relative_path,reason,state)
                            VALUES ('attention',:tid,:nonce,'left.mp4','incomplete','attention')""",
            'undigested': """DELETE FROM timelapse_publication_facts WHERE role='output' AND operation_id IN
                             (SELECT operation_id FROM timelapse_publications WHERE result_nonce=:nonce AND kind='encode')""",
        }
        with engine.begin() as c:
            c.execute(text(changes[kind]), dict(nonce=nonce, tid=tid))
    worker.run_once(engine, root)
    worker.run_once(engine, root)
    assert not copy.exists() and next(root.glob('encode_*.mp4')).exists()
    with Session(engine) as db:
        state = worker.status(db, root)
        assert state['kept'] == 1 and state['verified'] == state['waiting'] == 0


@pytest.mark.parametrize('boundary', ['claimed', 'copying', 'written', 'published', 'verified', 'delete_pending', 'deleted'])
def test_resume_at_each_boundary(archive, boundary, monkeypatch):
    worker, folder, engine, root, tid, nonce, client, headers = archive

    class Crash(BaseException):
        pass

    deleting = boundary in ('delete_pending', 'deleted')
    if deleting:
        worker.run_once(engine, root)
        assert client.delete(f'/timelapses/{tid}', headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 204
    stray = folder / 'unrelated.part'
    stray.write_bytes(b'keep')
    with monkeypatch.context() as patch:
        if boundary in ('claimed', 'delete_pending'):
            def interrupt(*args):
                raise Crash()
            patch.setattr(worker, 'process', interrupt)
        elif boundary in ('copying', 'verified', 'deleted'):
            change = worker.change

            def crash_after_commit(engine, row, phase, **kwargs):
                change(engine, row, phase, **kwargs)
                if phase == boundary:
                    raise Crash()
            patch.setattr(worker, 'change', crash_after_commit)
        else:
            fn = 'copy_video' if boundary == 'written' else 'publish'
            original = getattr(worker.storage, fn)

            def crash_after_write(*args, **kwargs):
                original(*args, **kwargs)
                raise Crash()
            patch.setattr(worker.storage, fn, crash_after_write)
        with pytest.raises(Crash):
            worker.run_once(engine, root)
    worker.run_once(engine, root)
    with engine.connect() as c:
        phase = c.execute(text('SELECT phase FROM timelapse_archive_copies')).scalar_one()
        assert phase == ('deleted' if deleting else 'verified')
    assert not list(folder.glob('*/*.part')) and stray.read_bytes() == b'keep'
    assert len(list(folder.glob('*/*.mp4'))) == (0 if deleting else 1)


@pytest.mark.parametrize('fault', ['source', 'full', 'corrupt', 'existing', 'delete', 'wrong_name'])
def test_failures_back_off_without_overwrite(archive, fault, monkeypatch):
    import errno
    from importlib import import_module
    worker, folder, engine, root, tid, nonce, client, headers = archive
    source = next(root.glob('encode_*.mp4'))
    original = source.read_bytes()
    if fault == 'source':
        source.write_bytes(b'X'*len(original))
    elif fault == 'full':
        def full(*args):
            raise OSError(errno.ENOSPC, 'no room')
        monkeypatch.setattr(worker.storage, 'copy_video', full)
    elif fault == 'corrupt':
        def corrupt(*args):
            worker_copy(*args)
            next(folder.glob('*/*.part')).write_bytes(b'X'*len(original))
        worker_copy = worker.storage.copy_video
        monkeypatch.setattr(worker.storage, 'copy_video', corrupt)
    else:
        worker.run_once(engine, root)
        copy, = folder.glob('*/*.mp4')
        if fault == 'wrong_name':
            with engine.begin() as c:
                c.execute(text("UPDATE timelapse_archive_copies SET relative_name='../not-the-archive.mp4'"))
        else:
            copy.write_bytes(b'X'*len(original))
        if fault == 'existing':
            with engine.begin() as c:
                import_module('core.schema.migrations.099_timelapse_archive').after_restore(c)
            assert 'archived_at' not in client.get('/timelapses', headers=headers).json()['timelapses'][0]
        else:
            assert client.delete(f'/timelapses/{tid}', headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 204
    worker.run_once(engine, root)
    worker.run_once(engine, root)
    with Session(engine) as db:
        state = worker.status(db, root)
        assert state['failed'] == 1 and state['verified'] == 0
        if fault == 'full':
            assert state['reasons'] == ['The archive is full.']
        row = db.execute(worker.copies.select()).mappings().one()
        assert row['attempts'] == 1 and row['next_attempt_at'] > worker.now()
    if fault in ('existing', 'delete', 'wrong_name'):
        assert copy.read_bytes() == (original if fault == 'wrong_name' else b'X'*len(original))
    else:
        assert not list(folder.glob('*/*.mp4'))


def test_age_disabled_and_id_reuse(archive):
    worker, folder, engine, root, tid, nonce, client, headers = archive
    with Session(engine) as db:
        worker.configure(db, root, True, 14)
        db.commit()
    worker.run_once(engine, root)
    assert not list(folder.glob('*/*.mp4'))
    with Session(engine) as db:
        worker.configure(db, root, True, 0)
        db.commit()
    worker.run_once(engine, root)
    copy, = folder.glob('*/*.mp4')
    with Session(engine) as db:
        worker.configure(db, root, False, 0)
        db.commit()
    assert client.delete(f'/timelapses/{tid}', headers={**headers, 'If-Match': f'"{nonce}"'}).status_code == 204
    with engine.begin() as c:
        c.execute(text("INSERT INTO timelapses(id,printer_id,print_job_id,filename,status) VALUES(:id,77,444,'other.mp4','ready')"), {'id': tid})
        from core.timelapse_ownership_schema import anchors
        owner = dict(c.execute(anchors.select().where(anchors.c.operation_id == nonce)).mappings().one())
        owner.update(operation_id='reused', filename='other.mp4')
        c.execute(anchors.insert().values(**owner))
        c.execute(text("UPDATE timelapses SET ownership_operation_id='reused' WHERE id=:id"), {'id': tid})
    assert 'archived_at' not in client.get('/timelapses', headers=headers).json()['timelapses'][0]
    worker.run_once(engine, root)
    assert not copy.exists()


@pytest.mark.parametrize('link_supported', [True, False])
def test_archive_without_native_rename_or_folder_sync(archive, monkeypatch, link_supported):
    import errno
    import os
    import stat
    worker, folder, engine, root, *_ = archive
    sync = os.fsync

    def unsupported(*args):
        raise worker.storage.RenameUnavailable()

    def no_link(*args, **kwargs):
        raise OSError(errno.EOPNOTSUPP, 'unsupported')

    def file_sync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, 'unsupported')
        sync(fd)

    with engine.begin() as c:
        c.execute(text("UPDATE printers SET name=:name WHERE id=77"), {'name': 'CON. <>:/?*|".'})
    monkeypatch.setattr(worker.storage, 'rename_noreplace', unsupported)
    monkeypatch.setattr(os, 'fsync', file_sync)
    if not link_supported:
        monkeypatch.setattr(os, 'link', no_link)
    worker.run_once(engine, root)
    copy, = folder.glob('*/*.mp4')
    assert copy.read_bytes() == next(root.glob('encode_*.mp4')).read_bytes()
    assert not set(copy.name).intersection('<>:/?*|"')
    assert not list(folder.glob('*/*.part'))
    with Session(engine) as db:
        status = worker.status(db, root)
        assert status['verified'] == 1 and status['bytes'] == copy.stat().st_size


def test_shutdown_and_symlinked_year_never_escape(archive):
    worker, folder, engine, root, *_ = archive
    stop = threading.Event()
    stop.set()
    assert not worker.run_once(engine, root, stop)
    with Session(engine) as db:
        assert db.execute(worker.copies.select()).first() is None
        year = next(worker.recordings(db))['recorded'].year
    (folder / str(year)).symlink_to(root)
    original = list(root.glob('*.mp4'))
    worker.run_once(engine, root)
    assert list(root.glob('*.mp4')) == original and not list(root.glob('*.part'))
    with Session(engine) as db:
        assert worker.status(db, root)['failed'] == 1


def test_oldest_first_and_retry_after_a_failed_write(archive, edit, monkeypatch):
    from core.timelapse_recipes import make_recipe
    from tests.test_contracts.test_timelapse_edit_publication import run
    worker, folder, engine, root, tid, nonce, *_ = archive
    later = run(edit, recipe=make_recipe('speed', multiplier=2))
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError('disconnected')
        patch.setattr(worker.storage, 'copy_video', fail)
        worker.run_once(engine, root)
    with engine.connect() as db:
        row = db.execute(worker.copies.select()).mappings().one()
        assert row['nonce'] == nonce and row['phase'] == 'failed'
    worker.run_once(engine, root)
    with engine.begin() as db:
        assert db.execute(text("SELECT nonce FROM timelapse_archive_copies WHERE phase='verified'")).scalar_one() == later['result_nonce']
        db.execute(text("UPDATE timelapse_archive_copies SET next_attempt_at=NULL WHERE phase='failed'"))
    worker.run_once(engine, root)
    assert len(list(folder.glob('*/*.mp4'))) == 2
    with Session(engine) as db:
        state = worker.status(db, root)
        assert state['verified'] == 2 and state['failed'] == 0 and state['last_run']


def test_daemon_skips_unconfigured_and_stops_on_exit(review_db, monkeypatch, tmp_path):
    from modules.archives import controlled_retention, timelapse_capture, timelapse_archive
    engine = review_db.get_bind()
    monkeypatch.setattr(timelapse_capture, 'engine', engine)
    monkeypatch.setattr(timelapse_capture, 'TIMELAPSE_DIR', tmp_path / 'capture')
    monkeypatch.setattr(timelapse_capture, 'SessionLocal', lambda: Session(engine))
    monkeypatch.setattr(timelapse_capture, '_capture_loop', lambda: None)
    monkeypatch.setattr(controlled_retention, 'start_worker', lambda *args: None)
    stop = threading.Event()
    monkeypatch.setattr(timelapse_archive, 'start_worker', lambda *args: stop)
    monkeypatch.delenv('ODIN_TIMELAPSE_ARCHIVE_DIR', raising=False)
    timelapse_capture.main_loop()
    assert not stop.is_set()
    monkeypatch.setenv('ODIN_TIMELAPSE_ARCHIVE_DIR', str(tmp_path / 'mount'))
    timelapse_capture.main_loop()
    assert stop.is_set()
