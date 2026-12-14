"""B233 recovery on disposable databases and real files, with synthetic camera and codecs."""
from collections import OrderedDict
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from core import controlled_retention
from core import db_compat
from core.models import AuditLog
from core.schema import bootstrap_database
from core.timelapse_publication_schema import namespaces, publications, retained
from core.timelapse_recipes import make_recipe
from modules.archives import timelapse_refusals, timelapse_recovery
from core.timelapse_media_lock import acquire_media_guard
from core.timelapse_publication_recovery import leftovers
from modules.archives.controlled_retention import purge_due
from modules.archives.timelapse_frame_publication import FrameJournal
from modules.organizations.routes_controlled_audiences import AudienceRequest, save
from modules.organizations.routes_controlled_parts import change_mark
from modules.organizations.routes_controlled_retention import PurgeAcknowledgement, acknowledge, preview
from tests.test_contracts.test_controlled_parts import mark
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_timelapse_edit_publication import edit, run
from tests.test_contracts.test_timelapse_frame_namespace import opened
from tests.test_contracts.test_timelapse_frame_receipts import Interrupted
from tests.test_contracts.test_timelapse_route_activation import (
    activated, encoder, frame_writer, owned_runtime, prepared_source,
)


pytestmark = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True,
)


@pytest.fixture
def review_db(native_engine, monkeypatch):
    # The standard school fixture cannot mark its jobs for controlled retention.
    sqlite = native_engine.dialect.name == 'sqlite'
    monkeypatch.setattr(db_compat, 'IS_SQLITE', sqlite)
    monkeypatch.setattr(db_compat, 'IS_POSTGRES', not sqlite)
    if sqlite:
        @event.listens_for(native_engine, 'connect')
        def enable_keys(connection, _):
            connection.execute('PRAGMA foreign_keys=ON')

    bootstrap_database(native_engine)
    with Session(native_engine) as db:
        db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(1,'Print team',TRUE)"))
        db.execute(text("INSERT INTO users(id,username,password_hash,role,is_active) "
                        "VALUES(3,'admin','fixture','admin',TRUE)"))
        db.commit()
        yield db


def recording(engine, tid):
    with engine.connect() as db:
        return db.execute(text("SELECT status, frame_count, retirement_operation_id FROM timelapses "
                               "WHERE id=:id"), {"id": tid}).one()


def publication(engine, kind):
    with engine.connect() as db:
        return db.execute(select(publications).where(publications.c.kind == kind)).mappings().one()


def restart(frame_writer, engine):
    bootstrap_database(engine)
    timelapse_recovery.started.clear()  # A new daemon process has no local publications.
    # The capture daemon runs this on tick zero, then every ten ticks.
    frame_writer[0].finalize_stale_timelapses()


def damage_frame(root, damage):
    frame = next(root.glob('frames_*/*.jpg'))
    if damage == 'lost':
        frame.unlink()
    else:
        frame.write_bytes(b'changed')


@pytest.fixture
def check_retirement(activated, tier_license, monkeypatch):
    client, engine, root, tid, nonce, token = activated
    monkeypatch.setattr(timelapse_refusals, '_recent', OrderedDict())
    tier_license('enterprise')

    class Clock:
        @staticmethod
        def now(tz):
            return datetime.now(tz) + timedelta(days=2)

    headers = {'Authorization': 'Bearer ' + token}

    def check(status, count, *, damaged=False, speed_copy=None):
        expected = (status, count, None)
        assert recording(engine, tid) == expected
        if speed_copy:
            identifier = speed_copy['result_tid']
            assert recording(engine, identifier) == ('failed', 0, None)
            response = client.delete(f'/timelapses/{identifier}', headers={
                **headers, 'If-Match': '"' + speed_copy['result_nonce'] + '"'})
            assert response.status_code == 204, response.text
        # Make retention genuinely due without rewriting any recording timestamps.
        admin = dict(id=3, role='admin', group_id=None, _auth_kind='session_jwt')
        with Session(engine) as db:
            audience = save(db, AudienceRequest(name='Print team', user_ids=[3]), admin)
            change_mark(db, 'jobs', 444, mark(audience_id=audience['id'], retention_days=1), admin)
            monkeypatch.setattr(controlled_retention, 'datetime', Clock)
            plan = preview(admin, db)
            assert plan['jobs'] == [444]
            due = plan['due_timelapse_ids']
            assert due == ([] if status == 'capturing' else [tid])
            acknowledge(PurgeAcknowledgement(jobs=plan['jobs']), admin, db)
        assert purge_due(engine, root) == (0 if damaged else 1)
        assert purge_due(engine, root) == 0
        path = f'/timelapses/{tid}'
        exact = {**headers, 'If-Match': f'"{nonce}"'}
        if damaged:
            assert recording(engine, tid) == expected
            detail = client.get(path, headers=headers)
            assert detail.headers['ETag'] == f'"{nonce}"'
            assert detail.json()['needs_attention']
            assert client.get('/timelapses', headers=headers).json()['timelapses'][0]['needs_attention']
            with engine.connect() as db:
                first = db.execute(select(leftovers).where(leftovers.c.state == 'attention')).all()
                assert first
                refusals = db.execute(select(AuditLog.id).where(AuditLog.action == 'controlled_part.purge_refused')).all()
                assert len(refusals) == (1 if status == 'ready' else 0)
            response = client.delete(path, headers=exact)
            assert response.status_code == 409, response.text
            reason = response.json()['detail']
            assert reason['reason'] == 'object_changed' and 'release' in reason['message']
            assert reason['leftovers'] == detail.json()['leftovers']
            with engine.connect() as db:
                assert db.execute(select(leftovers).where(leftovers.c.state == 'attention')).all() == first
            remaining = {p: (p.stat().st_ino,p.read_bytes()) for p in root.glob('frames_*/*.jpg')
                         if p.read_bytes() == b'changed'}
            response = client.delete(path+'?release=true', headers=exact)
            assert response.status_code == 200, response.text
            assert response.json()['leftovers'] == reason['leftovers']
            for p, before in remaining.items():
                assert (p.stat().st_ino,p.read_bytes()) == before
            assert set(root.glob('frames_*/*.jpg')) == set(remaining)
            assert not list(root.glob('encode_*.mp4'))
            saved = client.get('/timelapses/leftovers', headers=headers).json()['leftovers']
            assert {r['relative_path'] for r in saved} == {r['relative_path'] for r in reason['leftovers']}
            assert all(r['timelapse_id'] is None and r['actor_id'] == 3 for r in saved)
            with engine.connect() as db:
                assert db.execute(select(namespaces.c.phase)).scalar_one() == 'retired'
                audit = db.execute(select(AuditLog.details).where(AuditLog.action == 'timelapse_released')).scalar_one()
                assert audit['actor_id'] == 3 and audit['leftovers'] == reason['leftovers']
        with engine.connect() as db:
            assert db.execute(text('SELECT id FROM timelapses WHERE id=:tid'), {'tid':tid}).first() is None
        assert client.delete(path, headers=exact).status_code == 204
        assert bootstrap_database(engine)['applied'] == []

    return check


class TestInterruptedCapture:
    @pytest.fixture
    def prepared_source(self, frame_writer, review_db):
        # Use the authenticated router fixture before the usual successful encode.
        _, tid, root, nonce = frame_writer
        return review_db.get_bind(), root, tid, None, nonce

    @staticmethod
    def finish_job(db):
        db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
        db.commit()

    @pytest.mark.parametrize('phase', ['private_created', 'admitted'])
    def test_private_frame_commit(self, frame_writer, review_db, monkeypatch, check_retirement, phase):
        writer, tid, root, nonce = frame_writer
        advance = FrameJournal._advance

        def interrupt(self, identifier, expected, target, **kwargs):
            assert target == 'private_created'
            if phase == 'private_created':
                advance(self, identifier, expected, target, **kwargs)
            raise Interrupted()

        with monkeypatch.context() as patch:
            patch.setattr(FrameJournal, '_advance', interrupt)
            with pytest.raises(Interrupted):
                writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        engine = review_db.get_bind()
        row = publication(engine, 'frame')
        assert (row['phase'], row['state']) == (phase, 'active')
        output = root / row['private_directory'] / 'output.jpg'
        assert output.read_bytes() == b''
        self.finish_job(review_db)
        assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
        assert publication(engine, 'frame') == row
        timelapse_recovery.started.clear()
        with acquire_media_guard(root, tid):
            writer.finalize_stale_timelapses()
            assert publication(engine, 'frame') == row
        restart(frame_writer, engine)
        row = publication(engine, 'frame')
        assert (row['phase'], row['state']) == (phase, 'abandoned')
        check_retirement('failed', 0)
        assert output.exists() == (phase == 'admitted')
        if output.exists():
            assert output.read_bytes() == b''
            with engine.connect() as db:
                assert db.execute(select(leftovers.c.relative_path)).scalar_one() == row['private_directory']

    def test_changed_private_output_survives_recovery_and_delete(self, frame_writer, activated, monkeypatch):
        client, engine, root, tid, nonce, token = activated
        advance = FrameJournal._advance

        def interrupt(self, *args, **kwargs):
            advance(self, *args, **kwargs)
            raise Interrupted()

        with monkeypatch.context() as patch:
            patch.setattr(FrameJournal, '_advance', interrupt)
            with pytest.raises(Interrupted):
                frame_writer[0].capture_frame(77, tid, nonce=nonce, job_id=444)
        output = next(root.glob('publish_*/output.jpg'))
        output.write_bytes(b'not the original')
        before = output.stat().st_ino, output.read_bytes()
        restart(frame_writer, engine)
        assert recording(engine, tid) == ('failed', 0, None)
        headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
        assert client.delete(f'/timelapses/{tid}', headers=headers).status_code == 204
        assert (output.stat().st_ino, output.read_bytes()) == before
        item, = client.get('/timelapses/leftovers', headers=headers).json()['leftovers']
        assert item['relative_path'] == str(output.relative_to(root))
        assert item['byte_count'] == len(before[1]) and item['timelapse_id'] is None

    @pytest.mark.parametrize('phase', ['admitted', 'private_created', 'worker_admitted'])
    def test_interrupted_encode(self, encoder, review_db, monkeypatch, check_retirement, phase):
        writer, tid, root, nonce, module, _ = encoder
        advance = module.EncodeJournal._advance

        def interrupt(self, identifier, expected, target, **kwargs):
            if expected == phase:
                raise Interrupted()
            return advance(self, identifier, expected, target, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(module.EncodeJournal, '_advance', interrupt)
            with pytest.raises(Interrupted):
                writer.encode_timelapse(tid, printer_id=77, nonce=nonce, job_id=444)
        engine = review_db.get_bind()
        assert publication(engine, 'encode')['phase'] == phase
        restart((writer,), engine)
        assert publication(engine, 'encode')['state'] == 'abandoned'
        check_retirement('failed', 3)

    @pytest.mark.parametrize('damage', ['lost', 'altered'])
    def test_frame_damage_before_encode(self, frame_writer, review_db, check_retirement, caplog, damage):
        writer, tid, root, nonce = frame_writer
        assert writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        damage_frame(root, damage)
        writer.finalize_stale_timelapses()
        assert recording(review_db.get_bind(), tid) == ('capturing', 1, None)
        self.finish_job(review_db)
        restart(frame_writer, review_db.get_bind())
        assert f'Timelapse {tid} encode refused: frame_mismatch' in caplog.messages
        check_retirement('failed', 1, damaged=True)

    @pytest.mark.parametrize('retry', [False, True], ids=['no-retry', 'new-binding'])
    def test_orphan_zero_frames(self, frame_writer, review_db, check_retirement, retry):
        _, tid, root, nonce = frame_writer
        captured = (tid, nonce, root, None)
        opened(review_db, captured, commit=False)
        orphan, = root.glob('frames_*')
        assert review_db.execute(select(namespaces)).first() is None
        review_db.rollback()
        if retry:
            # A retry binds a different directory before the first camera response.
            assert opened(review_db, captured) != orphan.stat().st_ino
        self.finish_job(review_db)
        restart(frame_writer, review_db.get_bind())
        check_retirement('failed', 0)
        assert review_db.execute(select(leftovers.c.relative_path)).scalar_one() == orphan.name
        assert list(orphan.iterdir()) == []

    def test_disk_full_sweep_without_restart(self, frame_writer, activated, review_db, monkeypatch):
        import errno
        import os
        writer, tid, root, nonce = frame_writer
        client, engine, _, _, _, token = activated
        advance = FrameJournal._advance

        def disk_full(*args):
            raise OSError(errno.ENOSPC, 'No space left on device')

        def interrupt(self, *args, **kwargs):
            result = advance(self, *args, **kwargs)
            patch.setattr(os, 'write', disk_full)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(FrameJournal, '_advance', interrupt)
            assert not writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        self.finish_job(review_db)
        assert not writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        row = publication(engine, 'frame')
        assert (row['phase'], row['state']) == ('private_created', 'blocked')
        writer.finalize_stale_timelapses()
        assert publication(engine, 'frame')['state'] == 'abandoned'
        headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
        assert client.delete(f'/timelapses/{tid}', headers=headers).status_code == 204
        assert not list(root.glob('publish_*'))

    def interrupt_frame(self, frame_writer, review_db, monkeypatch, phase):
        writer, tid, root, nonce = frame_writer
        advance = FrameJournal._advance

        def interrupt(self, identifier, expected, target, **kwargs):
            if expected == phase:
                raise Interrupted()
            return advance(self, identifier, expected, target, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(FrameJournal, '_advance', interrupt)
            with pytest.raises(Interrupted):
                writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        self.finish_job(review_db)
        row = review_db.execute(select(publications).where(
            publications.c.kind == 'frame', publications.c.phase == phase)).mappings().one()
        review_db.rollback()
        return row

    @pytest.mark.parametrize('phase', ['publish_pending', 'published'])
    @pytest.mark.parametrize('changed', [False, True])
    def test_renamed_frame_sweep(self, frame_writer, review_db, monkeypatch, check_retirement, phase, changed):
        row = self.interrupt_frame(frame_writer, review_db, monkeypatch, phase)
        frame = frame_writer[2] / row['destination_path']
        assert frame.is_file()
        if changed:
            before = replace_same_bytes(frame)
        engine = review_db.get_bind()
        restart(frame_writer, engine)
        check_retirement('failed', 0)
        if changed:
            assert (frame.stat().st_ino, frame.read_bytes()) == before
            with engine.connect() as db:
                assert db.execute(select(leftovers.c.relative_path).where(
                    leftovers.c.state == 'abandoned')).scalar_one() == row['destination_path']
        else:
            assert not frame.parent.exists()

    @pytest.mark.parametrize('phase', ['output_ready', 'published'])
    def test_ctime_only_change_survives_sweep(self, frame_writer, review_db, monkeypatch, phase):
        row = self.interrupt_frame(frame_writer, review_db, monkeypatch, phase)
        root = frame_writer[2]
        path = root / (row['destination_path'] if phase == 'published' else row['private_directory'] + '/output.jpg')
        before = path.stat()
        path.chmod(0o400)
        path.chmod(before.st_mode)
        assert path.stat().st_ctime_ns != before.st_ctime_ns
        assert path.stat().st_mtime_ns == before.st_mtime_ns
        engine = review_db.get_bind()
        restart(frame_writer, engine)
        assert path.stat().st_ino == before.st_ino
        with engine.connect() as db:
            assert db.execute(select(leftovers.c.relative_path)).scalar_one() == str(path.relative_to(root))

    @pytest.mark.parametrize('phase,missing', [
        ('private_created', 'private_creation'), ('output_ready', 'private_creation'), ('output_ready', 'output'),
    ])
    def test_missing_private_fact_leaves_output(self, frame_writer, review_db, activated, monkeypatch, phase, missing):
        from core.timelapse_publication_schema import facts
        client, engine, _, tid, nonce, token = activated
        row = self.interrupt_frame(frame_writer, review_db, monkeypatch, phase)
        path = frame_writer[2] / row['private_directory'] / row['private_name']
        before = path.stat().st_ino, path.read_bytes()
        review_db.execute(facts.delete().where(facts.c.role == missing))
        review_db.commit()
        restart(frame_writer, engine)
        assert publication(engine, 'frame')['state'] == 'abandoned'
        headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
        assert client.delete(f'/timelapses/{tid}', headers=headers).status_code == 204
        assert (path.stat().st_ino, path.read_bytes()) == before
        with engine.connect() as db:
            assert db.execute(select(leftovers.c.relative_path)).scalar_one() == str(path.relative_to(frame_writer[2]))
        assert bootstrap_database(engine)['applied'] == []

    def test_delete_after_renamed_frame_preserves_only_replacement(self, frame_writer, review_db, activated, monkeypatch):
        client, engine, root, tid, nonce, token = activated
        writer = frame_writer[0]
        assert writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        self.interrupt_frame(frame_writer, review_db, monkeypatch, 'published')
        sibling, changed = sorted(root.glob('frames_*/*.jpg'))
        before = replace_same_bytes(changed)
        restart(frame_writer, engine)
        headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
        response = client.delete(f'/timelapses/{tid}', headers=headers)
        assert response.status_code == 204, response.text
        assert not sibling.exists()
        assert (changed.stat().st_ino, changed.read_bytes()) == before
        assert bootstrap_database(engine)['applied'] == []


@pytest.mark.parametrize('damage', ['lost', 'altered'])
def test_frame_damage_after_encode(prepared_source, frame_writer, check_retirement, damage):
    engine, root, _, _, _ = prepared_source
    damage_frame(root, damage)
    restart(frame_writer, engine)
    check_retirement('ready', 3, damaged=True)


@pytest.mark.parametrize('kind', ['trim', 'speed'])
@pytest.mark.parametrize('phase', ['admitted', 'private_created', 'worker_admitted'])
def test_early_edit(edit, frame_writer, monkeypatch, check_retirement, kind, phase):
    service, engine, _, _, _, _ = edit
    recipe = (make_recipe('trim', start_seconds=0, end_seconds=.09) if kind == 'trim'
              else make_recipe('speed', multiplier=2))
    advance = service.EditJournal.advance

    def interrupt(self, row, saved, target, **kwargs):
        if row['phase'] == phase:
            raise Interrupted()
        return advance(self, row, saved, target, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service.EditJournal, 'advance', interrupt)
        with pytest.raises(Interrupted):
            run(edit, recipe=recipe)
    row = publication(engine, kind)
    assert (row['phase'], row['state']) == (phase, 'active')
    restart(frame_writer, engine)
    assert publication(engine, kind)['state'] == 'abandoned'
    check_retirement('ready', 3, speed_copy=row if kind == 'speed' else None)


@pytest.mark.parametrize('kind', ['trim', 'speed'])
def test_retry_edit_with_a_new_operation(edit, frame_writer, monkeypatch, kind):
    service, engine, root, tid, nonce, _ = edit
    recipe = (make_recipe('trim', start_seconds=0, end_seconds=.09) if kind == 'trim'
              else make_recipe('speed', multiplier=2))
    video = next(root.glob('encode_*.mp4'))
    original = video.stat().st_ino, video.read_bytes()
    with monkeypatch.context() as patch:
        def interrupt(*args, **kwargs):
            raise Interrupted()
        patch.setattr(service.EditJournal, 'work', interrupt)
        with pytest.raises(Interrupted):
            run(edit, recipe=recipe)
    restart(frame_writer, engine)
    assert recording(engine, tid) == ('ready', 3, None)
    assert (video.stat().st_ino, video.read_bytes()) == original
    assert run(edit, 'b'*32, recipe=recipe, nonce=nonce)['phase'] == 'complete'
    assert bootstrap_database(engine)['applied'] == []


def test_interrupted_speed_after_rename(edit, activated, frame_writer, monkeypatch):
    client, engine, root, tid, nonce, token = activated
    service = edit[0]
    advance = service.EditJournal.advance

    def interrupt(self, row, saved, target, **kwargs):
        if target == 'complete':
            raise Interrupted()
        return advance(self, row, saved, target, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service.EditJournal, 'advance', interrupt)
        with pytest.raises(Interrupted):
            run(edit, recipe=make_recipe('speed', multiplier=2))
    op = publication(engine, 'speed')
    output = root / op['destination_path']
    before = output.stat().st_ino, output.read_bytes()
    restart(frame_writer, engine)
    assert recording(engine, op['result_tid']) == ('failed', 0, None)
    for identifier, version in ((tid, nonce), (op['result_tid'], op['result_nonce'])):
        headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{version}"'}
        response = client.delete(f'/timelapses/{identifier}', headers=headers)
        assert response.status_code == 204, response.text
    assert (output.stat().st_ino, output.read_bytes()) == before
    with engine.connect() as db:
        assert db.execute(select(leftovers.c.relative_path)).scalar_one() == op['destination_path']


@pytest.mark.parametrize('damage', ['lost', 'all_missing', 'altered', 'symlink', 'healthy'])
def test_release_video_and_replay(activated, damage, tmp_path):
    client, engine, root, tid, nonce, token = activated
    video = next(root.glob('encode_*.mp4'))
    external = tmp_path / 'outside'
    external.write_bytes(b'unrelated')
    if damage == 'all_missing':
        for item in [video, *root.glob('frames_*'), *root.glob('publish_*')]:
            item.rename(tmp_path / item.name)
    elif damage == 'lost':
        video.unlink()
    elif damage == 'altered':
        video.write_bytes(b'changed')
    elif damage == 'symlink':
        video.unlink()
        video.symlink_to(external)
    if video.exists():
        before = video.lstat().st_ino, video.read_bytes()
    path = f'/timelapses/{tid}'
    headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
    if damage != 'healthy':
        response = client.delete(path, headers=headers)
        assert response.status_code == 409
        assert video.name in response.json()['detail']['message']
    response = client.delete(path + '?release=true', headers=headers)
    if damage == 'healthy':
        assert response.status_code == 204
        assert not video.exists()
    else:
        assert response.status_code == 200, response.text
        assert response.json()['leftovers'][0]['relative_path'] == video.name
        assert client.delete(path + '?release=true', headers=headers).json() == response.json()
        if damage not in ('lost', 'all_missing'):
            assert (video.lstat().st_ino, video.read_bytes()) == before
        assert external.read_bytes() == b'unrelated'
    assert not list(root.glob('frames_*'))
    assert not list(root.glob('publish_*'))
    assert bootstrap_database(engine)['applied'] == []


def test_release_after_trim_keeps_changed_original(edit, activated):
    client, engine, root, tid, _, token = activated
    original = next(root.glob('encode_*.mp4'))
    nonce = run(edit)['result_nonce']
    original.write_bytes(b'changed original')
    before = original.stat().st_ino, original.read_bytes()
    headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
    path = f'/timelapses/{tid}'
    assert client.delete(path, headers=headers).status_code == 409
    response = client.delete(path + '?release=true', headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()['leftovers'][0]['relative_path'] == original.name
    assert not list(root.glob('trim_*.mp4'))
    assert (original.stat().st_ino, original.read_bytes()) == before
    with engine.connect() as db:
        assert db.execute(select(retained.c.state, retained.c.retire_operation_id)).one() == ('retired', nonce)
    assert bootstrap_database(engine)['applied'] == []


def test_release_and_leftovers_require_admin(activated):
    from core.auth import create_access_token
    client, engine, root, tid, nonce, _ = activated
    with engine.begin() as db:
        db.execute(text("INSERT INTO users(id,username,password_hash,role,is_active) "
                        "VALUES(4,'operator','fixture','operator',TRUE)"))
    token = create_access_token({'sub': 'operator', 'role': 'operator'})
    headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
    assert client.delete(f'/timelapses/{tid}?release=true', headers=headers).status_code == 403
    assert client.get('/timelapses/leftovers', headers=headers).status_code == 403
    assert recording(engine, tid) == ('ready', 3, None)


def replace_same_bytes(path):
    copy = path.with_suffix('.copy')
    copy.write_bytes(path.read_bytes())
    copy.chmod(path.stat().st_mode)
    copy.replace(path)
    return path.stat().st_ino, path.read_bytes()


def interrupt_delete(activated, monkeypatch):
    from modules.archives import timelapse_lifetime_action as action
    from core.timelapse_media_errors import RetirementUnavailable

    client, engine, _, tid, nonce, token = activated
    headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}

    def stop(*args, **kwargs):
        raise RetirementUnavailable('file_io')

    with monkeypatch.context() as patch:
        patch.setattr(action, 'retire_sealed_lifetime', stop)
        assert client.delete(f'/timelapses/{tid}', headers=headers).status_code == 503
    assert recording(engine, tid) == ('deleting', 3, nonce)
    return headers


def test_release_after_sealed_video_replacement(activated, monkeypatch):
    client, engine, root, tid, nonce, _ = activated
    headers = interrupt_delete(activated, monkeypatch)
    video = next(root.glob('encode_*.mp4'))
    before = replace_same_bytes(video)
    path = f'/timelapses/{tid}?release=true'
    response = client.delete(path, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()['leftovers'] == [timelapse_recovery.leftover(video.name, len(before[1]), 'object_changed')]
    assert (video.stat().st_ino, video.read_bytes()) == before
    assert not list(root.glob('frames_*')) and not list(root.glob('publish_*'))
    assert client.delete(path, headers=headers).json() == response.json()
    with engine.connect() as db:
        audit = db.execute(select(AuditLog.details).where(AuditLog.action == 'timelapse_released')).scalar_one()
        assert audit['actor_id'] == 3 and audit['leftovers'] == response.json()['leftovers']
        assert db.execute(select(AuditLog.details).where(AuditLog.action == 'retirement_revised')).scalar_one() == audit
    assert bootstrap_database(engine)['applied'] == []


def test_revised_plan_rolls_back_with_audit(activated, monkeypatch):
    from core import audit
    from core.timelapse_retirement_membership_schema import bindings
    from core.timelapse_retirement_schema import objects

    client, engine, root, tid, nonce, _ = activated
    headers = interrupt_delete(activated, monkeypatch)
    frame = next(root.glob('frames_*/*.jpg'))
    before = replace_same_bytes(frame)
    path = f'/timelapses/{tid}?release=true'
    original = audit.log_audit

    def fail(db, action, *args, **kwargs):
        if action == 'retirement_revised':
            raise RuntimeError('Audit unavailable')
        return original(db, action, *args, **kwargs)

    def snapshot():
        with engine.connect() as db:
            return [db.execute(select(table).order_by(*table.primary_key.columns)).all()
                    for table in (bindings, objects, leftovers)]

    sealed = snapshot()
    with monkeypatch.context() as patch:
        patch.setattr(audit, 'log_audit', fail)
        assert client.delete(path, headers=headers).status_code == 503
    assert snapshot() == sealed
    assert recording(engine, tid) == ('deleting', 3, nonce)
    assert client.delete(path, headers=headers).status_code == 200
    assert (frame.stat().st_ino, frame.read_bytes()) == before
    assert list(frame.parent.iterdir()) == [frame]
    assert not list(root.glob('encode_*.mp4'))
    assert bootstrap_database(engine)['applied'] == []


@pytest.mark.parametrize('sealed', [False, True])
def test_retention_replaced_video_once(activated, monkeypatch, tier_license, sealed):
    client, engine, root, tid, nonce, token = activated
    tier_license('enterprise')
    admin = dict(id=3, role='admin', group_id=None, _auth_kind='session_jwt')

    class Clock:
        @staticmethod
        def now(tz):
            return datetime.now(tz) + timedelta(days=2)

    with Session(engine) as db:
        audience = save(db, AudienceRequest(name='Print team', user_ids=[3]), admin)
        change_mark(db, 'jobs', 444, mark(audience_id=audience['id'], retention_days=1), admin)
        monkeypatch.setattr(controlled_retention, 'datetime', Clock)
        acknowledge(PurgeAcknowledgement(jobs=preview(admin, db)['jobs']), admin, db)
    if sealed:
        interrupt_delete(activated, monkeypatch)
    video = next(root.glob('encode_*.mp4'))
    before = replace_same_bytes(video)
    for _ in range(2):
        assert purge_due(engine, root) == 0
    with engine.connect() as db:
        assert db.execute(select(leftovers.c.relative_path).where(leftovers.c.state == 'attention')).all() == [(video.name,)]
        assert len(db.execute(select(AuditLog.id).where(AuditLog.action == 'controlled_part.purge_refused')).all()) == 1
    headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
    assert client.get(f'/timelapses/{tid}', headers=headers).json()['needs_attention']
    assert client.delete(f'/timelapses/{tid}', headers=headers).status_code == 409
    assert client.delete(f'/timelapses/{tid}?release=true', headers=headers).status_code == 200
    assert (video.stat().st_ino, video.read_bytes()) == before


def test_missing_frame_and_video_digest_release(activated):
    from core.timelapse_publication_schema import facts
    client, engine, root, tid, nonce, token = activated
    frame = next(root.glob('frames_*/*.jpg'))
    frame.unlink()
    video = next(root.glob('encode_*.mp4'))
    op = publication(engine, 'encode')
    with engine.begin() as db:
        db.execute(facts.update().where(facts.c.operation_id == op['operation_id'],
                   facts.c.role == 'output').values(digest_sha256='0'*64))
    headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
    response = client.delete(f'/timelapses/{tid}?release=true', headers=headers)
    assert response.status_code == 200, response.text
    assert video.exists() and not frame.parent.exists()
    assert len(response.json()['leftovers']) == 2
