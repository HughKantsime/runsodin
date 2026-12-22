"""B233 recovery on disposable databases and real files, with synthetic camera and codecs."""
import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import controlled_retention
from core import db_compat
from core.models import AuditLog
from core.schema import bootstrap_database
from core.timelapse_publication_schema import namespaces, publications, retained
from core.timelapse_recipes import make_recipe
from modules.archives import timelapse_refusals, timelapse_recovery
from core.timelapse_media_lock import acquire_media_guard, MediaGuard, MediaGuardUnavailable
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

    @pytest.mark.parametrize('exit_mode', ['false', 'cancel'])
    def test_writer_exit_releases_admission(self, frame_writer, review_db, monkeypatch, exit_mode):
        writer, tid, root, nonce = frame_writer
        engine = review_db.get_bind()
        attempts = []

        class SweepAtCommit(Session):
            def commit(self):
                admitted = self.scalar(select(publications.c.operation_id).where(publications.c.phase == 'admitted'))
                super().commit()
                if admitted:
                    attempts.append(timelapse_recovery.recover_publications(writer.SessionLocal, root))

        def stop(self, identifier, payload):
            if exit_mode == 'cancel':
                raise asyncio.CancelledError()
            return False

        with monkeypatch.context() as patch:
            patch.setattr(writer, 'SessionLocal', lambda: SweepAtCommit(engine))
            patch.setattr(FrameJournal, 'write', stop)
            if exit_mode == 'cancel':
                with pytest.raises(asyncio.CancelledError):
                    writer.capture_frame(77, tid, nonce=nonce, job_id=444)
            else:
                assert writer.capture_frame(77, tid, nonce=nonce, job_id=444) is False
        assert attempts == [False]
        assert publication(engine, 'frame')['state'] == 'active'
        assert recording(engine, tid) == ('capturing', 0, None)
        writer.finalize_stale_timelapses()
        assert publication(engine, 'frame')['state'] == 'abandoned'
        assert recording(engine, tid) == ('capturing', 0, None)
        self.finish_job(review_db)
        writer.finalize_stale_timelapses()
        assert recording(engine, tid) == ('failed', 0, None)

    def test_blocked_writer_keeps_lock_until_cleanup(self, frame_writer, review_db, monkeypatch):
        writer, tid, root, nonce = frame_writer
        engine = review_db.get_bind()
        advance = FrameJournal._advance

        def block(self, *args, **kwargs):
            row, _ = advance(self, *args, **kwargs)
            self._block(row, 'file_io')  # write() still owns output.jpg and both directories.
            assert not timelapse_recovery.recover_publications(writer.SessionLocal, root)
            assert publication(engine, 'frame')['state'] == 'blocked'
            assert (root / row['private_directory'] / 'output.jpg').exists()
            raise Interrupted()

        monkeypatch.setattr(FrameJournal, '_advance', block)
        with pytest.raises(Interrupted):
            writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
        assert publication(engine, 'frame')['state'] == 'abandoned'
        assert not list(root.glob('publish_*'))

    def test_sweep_catches_gap_between_captures(self, frame_writer, review_db, monkeypatch):
        writer, tid, root, nonce = frame_writer
        monkeypatch.setattr(FrameJournal, 'write', lambda *args: False)
        assert not writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        engine = review_db.get_bind()
        assert publication(engine, 'frame')['state'] == 'active'
        held = threading.Event()
        stop = threading.Event()
        cycles = []

        def cameras():
            while not stop.is_set():
                try:
                    with acquire_media_guard(root, tid + 1):
                        cycles.append(True)
                        if len(cycles) == 2:
                            held.set()
                        stop.wait(.05 if len(cycles) == 2 else .005)
                except MediaGuardUnavailable:
                    stop.wait(.001)

        thread = threading.Thread(target=cameras)
        thread.start()
        try:
            assert held.wait(2)
            start = time.monotonic()
            assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
            assert time.monotonic() - start < 3.5
        finally:
            stop.set()
            thread.join(2)
        assert not thread.is_alive()
        assert publication(engine, 'frame')['state'] == 'abandoned'
        # The job is still printing, so the recording goes on.
        assert recording(engine, tid) == ('capturing', 0, None)

    @pytest.mark.parametrize('failure', ['before_rename', 'after_rename'])
    @pytest.mark.parametrize('earlier', [0, 1])
    def test_one_failed_frame_never_ends_a_running_print(self, frame_writer, review_db, monkeypatch, earlier, failure):
        writer, tid, root, nonce = frame_writer
        engine = review_db.get_bind()
        capture = lambda: writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        for _ in range(earlier):
            assert capture()
        advance = FrameJournal._advance
        stop = 'admitted' if failure == 'before_rename' else 'publish_pending'

        def fail(self, identifier, expected, target, **kwargs):
            if expected == stop:
                raise OSError('synthetic disk failure')
            return advance(self, identifier, expected, target, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(FrameJournal, '_advance', fail)
            assert not capture()
        # The five-minute sweep runs right after the failed frame, in the same pass.
        writer.finalize_stale_timelapses()
        assert recording(engine, tid)[0] == 'capturing'
        for _ in range(3):
            assert capture()
        writer.finalize_stale_timelapses()
        assert recording(engine, tid)[0] == 'capturing'
        assert recording(engine, tid)[1] == earlier + 3
        # When the print is over, a frame that can never finish still ends the recording.
        with monkeypatch.context() as patch:
            patch.setattr(FrameJournal, '_advance', fail)
            assert not capture()
        self.finish_job(review_db)
        assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
        assert recording(engine, tid)[0] == 'failed'

    def test_print_that_ends_without_a_frame_closes_its_recording(self, frame_writer, review_db, monkeypatch):
        writer, tid, root, nonce = frame_writer
        engine = review_db.get_bind()
        with monkeypatch.context() as patch:
            patch.setattr(FrameJournal, 'write', lambda *args: False)
            assert not writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        writer.finalize_stale_timelapses()
        assert recording(engine, tid) == ('capturing', 0, None)
        self.finish_job(review_db)
        writer.finalize_stale_timelapses()
        assert recording(engine, tid) == ('failed', 0, None)

    def test_failed_last_frame_keeps_the_video(self, encoder, review_db, monkeypatch):
        writer, tid, root, nonce, *_ = encoder
        engine = review_db.get_bind()
        review_db.execute(text("UPDATE jobs SET status='printing' WHERE id=444"))
        review_db.commit()
        with monkeypatch.context() as patch:
            patch.setattr(FrameJournal, 'write', lambda *args: False)
            assert not writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        writer.finalize_stale_timelapses()
        assert recording(engine, tid)[0] == 'capturing'
        self.finish_job(review_db)
        writer.finalize_stale_timelapses()
        assert recording(engine, tid)[0] == 'ready'

    def test_sweep_timeout_warns_once_per_streak(self, frame_writer, monkeypatch, caplog):
        writer, tid, root, _ = frame_writer
        monkeypatch.setattr(timelapse_recovery, 'LOCK_WAIT_SECONDS', .02)
        for streak in (1, 2):
            assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
            with acquire_media_guard(root, tid):
                for attempt in range(1, 6):
                    start = time.monotonic()
                    assert not timelapse_recovery.recover_publications(writer.SessionLocal, root)
                    assert .015 <= time.monotonic() - start < .5
                    warnings = [m for m in caplog.messages if 'skipped' in m.lower()]
                    assert len(warnings) == streak - 1 + (attempt >= 3)
        assert timelapse_recovery.recover_publications(writer.SessionLocal, root)

    def test_sweep_releases_between_publications(self, frame_writer, review_db, monkeypatch):
        writer, tid, root, nonce = frame_writer
        monkeypatch.setattr(FrameJournal, 'write', lambda *args: False)
        for _ in range(2):
            assert not writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        abandon = timelapse_recovery._abandon
        guards = []

        def observe(db, guard, *args):
            guards.append(guard)
            return abandon(db, guard, *args)

        monkeypatch.setattr(timelapse_recovery, '_abandon', observe)
        assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
        assert len(guards) == 2 and guards[0] is not guards[1]
        assert review_db.scalars(select(publications.c.state)).all() == ['abandoned', 'abandoned']

    @pytest.mark.parametrize('interleave', ['capture', 'replace', 'complete', 'timeout'])
    def test_sweep_yields_during_source_verification(self, encoder, review_db, monkeypatch, interleave):
        writer, tid, root, nonce, module, orders = encoder
        review_db.execute(text("INSERT INTO printers(id,name,org_id,shared,timelapse_enabled,is_active) "
                               "VALUES(78,'Second printer',1,FALSE,TRUE,TRUE)"))
        review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,print_file_id,charged_to_org_id,status) "
                               "VALUES(445,'Second print',78,111,1,'printing')"))
        other = writer.get_or_create_timelapse(review_db, 78, 445, return_ticket=True)

        def encode():
            return writer.encode_timelapse(tid, printer_id=77, nonce=nonce, job_id=444)

        def interrupt(self, identifier):
            raise Interrupted()

        with monkeypatch.context() as patch:
            patch.setattr(module.EncodeJournal, 'resume', interrupt)
            with pytest.raises(Interrupted):
                encode()
        engine = review_db.get_bind()
        assert publication(engine, 'encode')['phase'] == 'output_ready'
        verify = module.EncodeJournal._verify
        close = MediaGuard.close
        hashed = []
        results = []

        def slow_source(self, directory, name, *args, **kwargs):
            result = verify(self, directory, name, *args, **kwargs)
            if name.endswith('.jpg'):
                hashed.append(name)
                time.sleep(.12)  # Slow storage, longer than one verification slice.
            return result

        def between_slices(guard):
            close(guard)
            if results or not 0 < len(hashed) < 3:
                return
            results.append(None)
            if interleave == 'capture':
                # One real, non-blocking capture attempt while the encode is still pending.
                results[0] = writer.capture_frame(78, other.timelapse_id, nonce=other.nonce, job_id=445)
            elif interleave == 'replace':
                results[0] = replace_same_bytes(next(root.glob('frames_*/' + hashed[0])))
            elif interleave == 'timeout':
                results[0] = acquire_media_guard(root, other.timelapse_id)
            else:
                results[0] = encode()

        monkeypatch.setattr(module.EncodeJournal, '_verify', slow_source)
        monkeypatch.setattr(MediaGuard, 'close', between_slices)
        start = time.monotonic()
        if interleave == 'timeout':
            monkeypatch.setattr(timelapse_recovery, 'LOCK_WAIT_SECONDS', .02)
            try:
                assert not timelapse_recovery.recover_publications(writer.SessionLocal, root)
                assert publication(engine, 'encode')['state'] == 'active'
                assert recording(engine, tid) == ('encoding', 3, None)
            finally:
                if results:
                    results[0].close()
        assert timelapse_recovery.recover_publications(writer.SessionLocal, root)
        # B256 keeps work.lock across recovery pauses, excluding a second encode.
        if interleave == 'complete':
            assert results == [False]
        else:
            assert results and results[0]
        assert len(orders) == 1
        if interleave == 'replace':
            assert publication(engine, 'encode')['state'] == 'abandoned'
            assert not list(root.glob('encode_*.mp4'))
        else:
            assert publication(engine, 'encode')['state'] == 'complete'
            assert recording(engine, tid) == ('ready', 3, None)
            assert review_db.scalar(text("SELECT COUNT(*) FROM audit_logs WHERE action='timelapse_encode_complete'")) == 1
            if interleave == 'capture':
                assert time.monotonic() - start < writer.CAPTURE_INTERVAL
                assert recording(engine, other.timelapse_id) == ('capturing', 1, None)

    def test_other_process_cannot_abandon_live_frame(self, frame_writer, review_db, monkeypatch):
        writer, tid, root, nonce = frame_writer
        engine = review_db.get_bind()
        # The media flock is a file lock, so the proof is the same on both databases.
        url = engine.url.render_as_string(hide_password=False)
        child = """
import sys
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from modules.archives.timelapse_recovery import recover_publications
sessions = sessionmaker(create_engine(sys.argv[1]))
print(recover_publications(sessions, sys.argv[2]))
"""

        def sweep():
            return subprocess.check_output(
                [sys.executable, '-c', child, url, str(root)],
                cwd=Path(__file__).resolve().parents[2] / 'backend', timeout=30, text=True,
                env={**os.environ, 'DATABASE_URL': url},
            ).strip().splitlines()[-1]

        def interrupt(self, identifier, payload):
            assert sweep() == 'False'
            assert publication(engine, 'frame')['state'] == 'active'
            raise Interrupted()

        monkeypatch.setattr(FrameJournal, 'write', interrupt)
        with pytest.raises(Interrupted):
            writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        assert sweep() == 'True'
        assert publication(engine, 'frame')['state'] == 'abandoned'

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
        with engine.begin() as db:
            db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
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

    def test_changed_encode_cannot_resume_or_be_unlinked(self, encoder, review_db, monkeypatch, check_retirement):
        writer, tid, root, nonce, module, orders = encoder
        with monkeypatch.context() as patch:
            def interrupt(self, identifier):
                raise Interrupted()
            patch.setattr(module.EncodeJournal, 'resume', interrupt)
            with pytest.raises(Interrupted):
                writer.encode_timelapse(tid, printer_id=77, nonce=nonce, job_id=444)
        row = publication(review_db.get_bind(), 'encode')
        assert row['phase'] == 'output_ready'
        path = root / row['private_directory'] / row['private_name']
        before = replace_same_bytes(path)
        writer.finalize_stale_timelapses()
        assert len(orders) == 1
        assert publication(review_db.get_bind(), 'encode')['state'] == 'abandoned'
        check_retirement('failed', 3)
        assert (path.stat().st_ino, path.read_bytes()) == before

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

    @pytest.mark.parametrize('change', ['mtime', 'digest'])
    def test_pending_rename_requires_pre_rename_facts(self, frame_writer, review_db, monkeypatch, change):
        row = self.interrupt_frame(frame_writer, review_db, monkeypatch, 'publish_pending')
        writer, _, root, _ = frame_writer
        path = root / row['destination_path']
        before = path.stat()
        if change == 'digest':
            path.write_bytes(b'x' * before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + (1_000_000_000 if change == 'mtime' else 0)))
        contents = path.read_bytes()
        writer.finalize_stale_timelapses()
        assert (path.stat().st_ino, path.read_bytes()) == (before.st_ino, contents)
        assert review_db.execute(select(leftovers.c.relative_path, leftovers.c.reason)).one() == (
            row['destination_path'], 'object_changed')

    @pytest.mark.parametrize('phase', ['publish_pending', 'published'])
    def test_no_destination_stamp_after_chmod(self, frame_writer, review_db, monkeypatch, phase):
        from core.timelapse_manifest import _root
        from core.timelapse_publication_schema import facts
        row = self.interrupt_frame(frame_writer, review_db, monkeypatch, phase)
        _, tid, root, _ = frame_writer
        path = root / row['destination_path']
        before = path.stat()
        path.chmod(0o400)
        path.chmod(before.st_mode)
        assert path.stat().st_ctime_ns != before.st_ctime_ns
        assert path.stat().st_mtime_ns == before.st_mtime_ns
        saved = {r['role']: r for r in review_db.execute(select(facts)).mappings()}
        # tp_published prevents persisting a missing published stamp. Exercise
        # the defensive read using the same facts as a real interrupted rename.
        with acquire_media_guard(root, tid) as guard, _root(root) as (fd, identity):
            result = timelapse_recovery._frame_destination(
                fd, identity, guard, dict(row, published_ctime_ns=None), saved)
        if phase == 'published':
            assert result == [timelapse_recovery.leftover(row['destination_path'], before.st_size, 'unconfirmed_output')]
            assert path.stat().st_ino == before.st_ino
        else:
            # Rename itself can change ctime. All stored pre-rename facts still match.
            assert result == [] and not path.exists()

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


def test_abandoned_frame_uses_its_source_version(activated, frame_writer):
    from core.timelapse_publication_schema import facts
    client, engine, root, tid, version, token = activated
    encode = publication(engine, 'encode')
    assert version != encode['source_lifetime']
    # New captures always use the initial version. Model a valid retained
    # journal with two encode sources and a third, interrupted frame on the
    # derived version. Both bootstrap and operation() must accept the graph.
    path = sorted(root.glob('frames_*/*.jpg'))[-1]
    relative = str(path.relative_to(root))
    with engine.begin() as db:
        db.execute(facts.delete().where(facts.c.operation_id == encode['operation_id'],
                   facts.c.role == 'source', facts.c.relative_path == relative))
        db.execute(publications.update().where(publications.c.destination_path == relative).values(
            source_nonce=version, result_nonce=version, source_filename=encode['destination_path'],
            state='active', phase='published', completed_at=None))
    before = replace_same_bytes(path)
    restart(frame_writer, engine)
    with engine.connect() as db:
        assert db.execute(select(leftovers.c.version_nonce, leftovers.c.relative_path)).one() == (version, relative)
    headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{version}"'}
    response = client.delete(f'/timelapses/{tid}', headers=headers)
    assert response.status_code == 204, response.text
    assert (path.stat().st_ino, path.read_bytes()) == before
    assert bootstrap_database(engine)['applied'] == []


def test_reopen_cannot_drop_unreleased_objects(activated, monkeypatch):
    from core.timelapse_retirement_membership_schema import bindings
    _, engine, root, tid, nonce, _ = activated
    interrupt_delete(activated, monkeypatch)
    video = next(root.glob('encode_*.mp4'))
    item = timelapse_recovery.leftover(video.name, video.stat().st_size, 'object_changed')
    frame = next(root.glob('frames_*/*.jpg'))
    other = timelapse_recovery.leftover(str(frame.relative_to(root)), frame.stat().st_size, 'object_changed')
    old_version = publication(engine, 'encode')['source_nonce']
    with engine.connect() as db:
        count = db.scalar(select(bindings.c.object_count))
        assert count > 2
        timelapse_recovery.record(db, 'released', [item], tid, nonce, 3)
        timelapse_recovery.record(db, 'released', [other], tid, old_version, 3)
        with pytest.raises(IntegrityError, match='retirement membership differs'):
            db.execute(bindings.update().where(bindings.c.operation_id == nonce).values(
                phase='building', sealed_at=None, object_count=count - 2))
        db.rollback()


@pytest.fixture
def due_recording(activated, monkeypatch, tier_license):
    _, engine, _, _, _, _ = activated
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
    return activated


def count_captures(monkeypatch):
    from unittest.mock import Mock
    from modules.archives import timelapse_lifetime_prepare as prep
    capture = Mock(wraps=prep._capture)
    monkeypatch.setattr(prep, '_capture', capture)
    return capture


@pytest.mark.parametrize('replaced', [False, True], ids=['missing', 'replaced'])
def test_reopen_accounts_for_children_of_changed_directory(due_recording, monkeypatch, tmp_path, replaced):
    client, engine, root, tid, _, _ = due_recording
    headers = interrupt_delete(due_recording, monkeypatch)
    folder = next(root.glob('frames_*'))
    paths = {str(p.relative_to(root)) for p in folder.iterdir()} | {folder.name}
    folder.rename(tmp_path / folder.name)
    if replaced:
        folder.mkdir(mode=0o700)
    capture = count_captures(monkeypatch)
    for _ in range(2):
        assert purge_due(engine, root) == 0
    assert capture.call_count == 1
    response = client.delete(f'/timelapses/{tid}?release=true', headers=headers)
    assert response.status_code == 200, response.text
    assert {r['relative_path'] for r in response.json()['leftovers']} == paths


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
def test_retention_replaced_video_once(due_recording, monkeypatch, sealed):
    client, engine, root, tid, nonce, token = due_recording
    if sealed:
        interrupt_delete(due_recording, monkeypatch)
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


@pytest.mark.parametrize('damage', ['digest', 'replaced_frame', 'sealed'])
def test_retention_without_request_records_once(due_recording, monkeypatch, damage):
    from core.timelapse_media_errors import RecordingConflict
    from core.timelapse_publication_schema import facts
    from modules.archives import timelapse_lifetime_prepare as prep

    _, engine, root, tid, nonce, _ = due_recording
    if damage == 'sealed':
        interrupt_delete(due_recording, monkeypatch)
    path = next(root.glob('frames_*/*.jpg' if damage == 'replaced_frame' else 'encode_*.mp4'))
    if damage == 'digest':
        op = publication(engine, 'encode')
        with engine.begin() as db:
            db.execute(facts.update().where(facts.c.operation_id == op['operation_id'],
                       facts.c.role == 'output').values(digest_sha256='0'*64))
    else:
        replace_same_bytes(path)
    capture = count_captures(monkeypatch)
    with Session(engine) as db:
        principal = controlled_retention.retention_principal(db, tid, nonce)
    with pytest.raises(RecordingConflict):
        prep.prepare_lifetime_retirement(engine, root, tid, principal, expected_nonce=nonce)
    with engine.connect() as db:
        first = db.execute(select(leftovers)).mappings().one()
        assert (first['state'], first['version_nonce'], first['timelapse_id'], first['actor_id']) == (
            'attention', nonce, tid, None)
        assert (first['relative_path'], first['byte_count'], first['reason']) == (
            str(path.relative_to(root)), path.stat().st_size, 'object_changed')
    assert purge_due(engine, root) == 0
    with pytest.raises(RecordingConflict):
        prep.prepare_lifetime_retirement(engine, root, tid, principal, expected_nonce=nonce)
    assert capture.call_count == 1
    with engine.connect() as db:
        assert db.execute(select(leftovers)).mappings().one() == first


@pytest.mark.parametrize('pattern', ['encode_*.mp4', 'frames_*/*.jpg'], ids=['video', 'frame'])
def test_scheduled_retention_rechecks_only_changed_files(due_recording, monkeypatch, pattern):
    _, engine, root, _, nonce, _ = due_recording
    path = next(root.glob(pattern))
    replace_same_bytes(path)
    capture = count_captures(monkeypatch)
    for attempt in (1, 2):
        for _ in range(2):
            assert purge_due(engine, root) == 0
            assert capture.call_count == attempt
            with engine.connect() as db:
                row = db.execute(select(leftovers).where(leftovers.c.version_nonce == nonce)).mappings().one()
                assert (row['relative_path'], row['reason'], row['state']) == (
                    str(path.relative_to(root)), 'object_changed', 'attention')
        if attempt == 1:
            replace_same_bytes(path)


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
