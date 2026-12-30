"""Manual retry through the authenticated router, real recovery, locks and synthetic codec."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
import secrets
from threading import Barrier

import pytest
from sqlalchemy import event, inspect, select, text

from core.auth import hash_password
from core.timelapse_media_lock import acquire_work_guard
from core.timelapse_publication_recovery import publications
from core.timelapse_publication_schema import facts
from modules.archives import timelapse_retry
from modules.archives.timelapse_recovery import recover_publications
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_timelapse_encoder_publication import encode
from tests.test_contracts.test_timelapse_route_activation import activated, encoder, frame_writer, owned_runtime
from tests.test_contracts.test_timelapse_undeletable_states import review_db


pytestmark = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True,
)


@pytest.fixture
def prepared_source(frame_writer, review_db):
    _, tid, root, nonce = frame_writer
    return review_db.get_bind(), root, tid, None, nonce


@pytest.fixture
def recording(activated, encoder):
    client, engine, root, tid, nonce, token = activated
    client.headers['Authorization'] = 'Bearer ' + token
    return client, f'/timelapses/{tid}', engine


def timeout(encoder, monkeypatch, *, blocked=False):
    writer, _, root, _, module, _ = encoder

    def unanswered(group, manifest, **kwargs):
        os.write(kwargs['output_fd'], b'partial video')
        raise ValueError('Worker did not return a result')

    with monkeypatch.context() as patch:
        patch.setattr(module, 'complete_media_transport', unanswered)
        assert not encode(encoder)
        if blocked:
            assert not encode(encoder)
    assert recover_publications(writer.SessionLocal, root)


@pytest.fixture
def failed(recording, encoder, monkeypatch):
    timeout(encoder, monkeypatch)
    return recording


def snapshot(engine):
    with engine.connect() as db:
        counts = {name: db.exec_driver_sql(f'SELECT COUNT(*) FROM "{name}"').scalar_one()
                  for name in inspect(db).get_table_names() if name.startswith('timelapse')}
        row = db.execute(text('SELECT * FROM timelapses')).mappings().one()
        audits = db.execute(text("SELECT COUNT(*) FROM audit_logs WHERE action='timelapse.video_retry'")).scalar_one()
        return counts, row, audits


def assert_refused(recording, *, busy=False):
    client, path, engine = recording
    before = snapshot(engine)
    assert client.get(path).json()['can_retry_video'] is busy
    assert client.get('/timelapses').json()['timelapses'][0]['can_retry_video'] is busy
    response = client.post(path + '/retry-video')
    assert response.status_code == 409, response.text
    assert response.json()['detail'] == ('busy' if busy else 'not_retryable')
    assert snapshot(engine) == before


@pytest.mark.parametrize('blocked', [True, False])
def test_retry_then_sweep_preserves_abandoned_attempt(recording, encoder, monkeypatch, blocked):
    client, path, engine = recording
    writer, tid, root, nonce, module, _ = encoder
    timeout(encoder, monkeypatch, blocked=blocked)
    with engine.begin() as db:
        db.execute(text("UPDATE users SET role='operator',group_id=1 WHERE id=3"))
        old = db.execute(select(publications).where(publications.c.kind == 'encode')).mappings().one()
        old_facts = select(facts).where(facts.c.operation_id == old.operation_id).order_by(*facts.primary_key.columns)
        saved = db.execute(old_facts).all()
    assert old.state == 'abandoned' and old.abandoned_reason == ('phase_uncertain' if blocked else 'interrupted')
    output = root / old.private_directory / 'output.mp4'
    assert output.read_bytes() == b'partial video'
    assert client.get(path).json()['can_retry_video'] is True
    assert client.get('/timelapses').json()['timelapses'][0]['can_retry_video'] is True
    before = snapshot(engine)
    response = client.post(path + '/retry-video')
    assert response.status_code == 202, response.text
    assert response.json() == client.get(path).json()
    assert response.json()['can_retry_video'] is False
    assert snapshot(engine) == (before[0], dict(before[1], status='capturing', completed_at=None), 1)
    with engine.connect() as db:
        assert db.execute(text("SELECT entity_type,entity_id,actor_user_id FROM audit_logs "
                               "WHERE action='timelapse.video_retry'")).one() == ('timelapse', tid, 3)

    # The normal encoder fixture assumes a single operation. Supply the next worker's bytes.
    def success(group, manifest, **kwargs):
        fd = kwargs['output_fd']
        os.write(fd, b'replacement video')
        os.fsync(fd)
        return module.file_facts(fd)

    monkeypatch.setattr(module, 'complete_media_transport', success)
    writer.finalize_stale_timelapses()
    assert client.get(path).json()['status'] == 'ready'
    with engine.connect() as db:
        ops = db.execute(select(publications).where(publications.c.kind == 'encode')).mappings().all()
        assert len(ops) == 2 and old in ops
        new = next(op for op in ops if op.state == 'complete')
        assert new.result_nonce != old.result_nonce and new.private_directory != old.private_directory
        assert db.execute(old_facts).all() == saved
    assert output.read_bytes() == b'partial video'


def test_two_posts_admit_once(failed):
    client, path, engine = failed
    gate = Barrier(2)

    def post(_):
        gate.wait(timeout=10)
        return client.post(path + '/retry-video').status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(post, range(2))) == [202, 409]
    assert snapshot(engine)[2] == 1


@pytest.mark.parametrize('change', [
    "UPDATE timelapses SET status='encoding'",
    "UPDATE timelapses SET retirement_operation_id=ownership_operation_id",
    "UPDATE timelapses SET ownership_operation_id=NULL",
    "UPDATE jobs SET status='printing'",
    "DELETE FROM jobs WHERE id=444",
    "UPDATE timelapse_frame_namespaces SET phase='retiring'",
])
def test_ineligible_recording_does_not_change(failed, change):
    with failed[2].begin() as db:
        db.execute(text(change))
    assert_refused(failed)


def test_nonblocking_work_lock(failed, frame_writer):
    _, tid, root, _ = frame_writer
    with acquire_work_guard(root, tid):
        assert_refused(failed, busy=True)


def test_hidden_recording_does_not_disclose_lock(failed, frame_writer):
    client, path, engine = failed
    _, tid, root, _ = frame_writer
    with engine.begin() as db:
        db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(2,'Other group',TRUE)"))
        db.execute(text("UPDATE users SET role='operator',group_id=2 WHERE id=3"))
    with ExitStack() as locks:
        if engine.dialect.name == 'postgresql':
            holder = locks.enter_context(engine.begin())
            assert holder.scalar(text('SELECT id FROM timelapses WHERE id=:id FOR UPDATE'), {'id': tid}) == tid
        else:
            locks.enter_context(acquire_work_guard(root, tid))
        hidden = client.post(path + '/retry-video')
        missing = client.post('/timelapses/999999/retry-video')
        assert hidden.status_code == missing.status_code == 404 and hidden.json() == missing.json()
        with engine.begin() as db:
            db.execute(text("UPDATE users SET group_id=1 WHERE id=3"))
        assert_refused(failed, busy=True)


def test_pending_encode_at_work_lock_prevents_retry(failed, monkeypatch):
    client, path, engine = failed
    before = snapshot(engine)
    fence = timelapse_retry.fence

    def fenced(db, evidence):
        # Use the request transaction so SQLite needs no second writer.
        def acquire(root, tid):
            old = db.execute(select(publications).where(publications.c.kind == 'encode')).mappings().one()
            db.execute(publications.insert(), dict(old, operation_id='pending', private_directory='pending',
                       destination_path='pending.mp4', state='active', phase='admitted',
                       abandoned_reason=None, abandoned_at=None))
            return acquire_work_guard(root, tid)

        monkeypatch.setattr(timelapse_retry, 'acquire_work_guard', acquire)
        return fence(db, evidence)

    monkeypatch.setattr(timelapse_retry, 'fence', fenced)
    response = client.post(path + '/retry-video')
    assert response.status_code == 409 and response.json()['detail'] == 'not_retryable'
    assert snapshot(engine) == before


def test_job_resumes_after_eligibility_read(failed, monkeypatch):
    client, path, engine = failed
    before = snapshot(engine)
    eligible = timelapse_retry.retryable_videos

    def resume_job(db, items):
        result = eligible(db, items)
        if result:
            db.execute(text("UPDATE jobs SET status='printing' WHERE id=444"))
        return result

    monkeypatch.setattr(timelapse_retry, 'retryable_videos', resume_job)
    response = client.post(path + '/retry-video')
    assert response.status_code == 409 and response.json()['detail'] == 'not_retryable'
    assert snapshot(engine) == before


def test_pending_encode_prevents_retry(failed, encoder, monkeypatch):
    _, _, engine = failed
    before = snapshot(engine)[1]
    with engine.begin() as db:
        db.execute(text("UPDATE timelapses SET status='capturing', completed_at=NULL"))
    monkeypatch.setattr(encoder[4].EncodeJournal, 'work', lambda *args: False)
    assert not encode(encoder)
    with engine.begin() as db:
        db.execute(text("UPDATE timelapses SET status='failed', completed_at=:stamp"), {'stamp': before.completed_at})
        assert db.execute(text("SELECT COUNT(*) FROM timelapse_publications WHERE kind='encode' AND state='active'")).scalar_one() == 1
    assert_refused(failed)


def test_cap_then_delete(failed, encoder, monkeypatch):
    client, path, engine = failed
    for _ in range(2):
        assert client.post(path + '/retry-video').status_code == 202
        timeout(encoder, monkeypatch)
    assert_refused(failed)
    response = client.delete(path, headers={'If-Match': f'"{encoder[3]}"'})
    assert response.status_code == 204, response.text


def test_new_frame_mismatch_supersedes_old_timeout(failed, encoder):
    client, path, _ = failed
    assert client.post(path + '/retry-video').status_code == 202
    next(encoder[2].glob('frames_*/*.jpg')).unlink()
    encoder[0].finalize_stale_timelapses()
    assert client.get(path).json()['status'] == 'failed'
    assert_refused(failed)


def test_interruption_before_launch_is_not_a_worker_timeout(recording, encoder, monkeypatch):
    writer, _, root, _, module, _ = encoder
    monkeypatch.setattr(module.EncodeJournal, 'work', lambda *args: False)
    assert not encode(encoder)
    assert recover_publications(writer.SessionLocal, root)
    assert_refused(recording)


def test_insufficient_frames_without_encode(activated, frame_writer):
    client, engine, root, tid, nonce, token = activated
    client.headers['Authorization'] = 'Bearer ' + token
    writer = frame_writer[0]
    assert writer.capture_frame(77, tid, nonce=nonce, job_id=444)
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET status='completed'"))
    writer.finalize_stale_timelapses()
    assert snapshot(engine)[1].status == 'failed'
    assert_refused((client, f'/timelapses/{tid}', engine))


def test_role_scope_and_hidden_recordings(failed):
    client, path, engine = failed
    url = path + '/retry-video'
    key = 'odin_' + secrets.token_hex(24)
    with engine.begin() as db:
        db.execute(text("INSERT INTO api_tokens(name,user_id,token_prefix,token_hash,scopes) "
                        "VALUES('reader',3,:prefix,:digest,:scopes)"),
                   dict(prefix=key[:10], digest=hash_password(key), scopes='["read:printers"]'))
    assert client.post(url, headers={'Authorization': '', 'X-API-Key': key}).status_code == 403
    with engine.begin() as db:
        db.execute(text("UPDATE users SET role='viewer' WHERE id=3"))
    assert client.post(url).status_code == 403
    with engine.begin() as db:
        db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(2,'Other group',TRUE)"))
        db.execute(text("UPDATE users SET role='operator',group_id=2 WHERE id=3"))
    hidden = client.post(url)
    missing = client.post('/timelapses/999999/retry-video')
    assert hidden.status_code == missing.status_code == 404 and hidden.json() == missing.json()
    assert snapshot(engine)[2] == 0


def test_audit_insert_failure_rolls_back(failed):
    client, path, engine = failed
    before = snapshot(engine)

    def reject(conn, cursor, statement, parameters, context, many):
        if statement.startswith('INSERT INTO audit_logs'):
            raise RuntimeError('audit insert refused')

    event.listen(engine, 'before_cursor_execute', reject)
    try:
        with pytest.raises(RuntimeError, match='audit insert refused'):
            client.post(path + '/retry-video')
    finally:
        event.remove(engine, 'before_cursor_execute', reject)
    assert snapshot(engine) == before


def test_list_batches_retry_checks_for_mixed_results(failed):
    client, _, engine = failed
    filename = snapshot(engine)[1].filename
    with engine.begin() as db:
        db.execute(text("""INSERT INTO timelapse_ownership_anchors
            (operation_id,timelapse_id,printer_id,scheduled_job_id,filename,owner_state,ownership_source,capture_printer_shared)
            VALUES ('other',99,77,444,'other.mp4','unresolved','capture_unresolved',FALSE)"""))
        db.execute(text("""INSERT INTO timelapses
            (id,printer_id,print_job_id,filename,ownership_operation_id,status,completed_at)
            VALUES (99,77,444,'other.mp4','other','failed',CURRENT_TIMESTAMP)"""))
    queries = []

    def observe(conn, cursor, statement, parameters, context, many):
        if 'timelapse_publications' in statement:
            queries.append(statement)

    event.listen(engine, 'before_cursor_execute', observe)
    try:
        items = client.get('/timelapses').json()['timelapses']
    finally:
        event.remove(engine, 'before_cursor_execute', observe)
    assert {t['filename']: t['can_retry_video'] for t in items} == {
        filename: True, 'other.mp4': False,
    }
    assert len(queries) == 1
