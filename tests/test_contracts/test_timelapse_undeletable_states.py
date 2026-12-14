"""B233 reproduction on disposable SQLite and real files, with synthetic camera and codecs."""
from collections import OrderedDict
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core import controlled_retention
from core.database_config import create_database_engine
from core.models import AuditLog
from core.schema import bootstrap_database
from core.timelapse_publication_schema import namespaces, publications
from core.timelapse_recipes import make_recipe
from modules.archives import timelapse_refusals
from modules.archives.controlled_retention import purge_due
from modules.archives.timelapse_frame_publication import FrameJournal
from modules.organizations.routes_controlled_audiences import AudienceRequest, save
from modules.organizations.routes_controlled_parts import change_mark
from modules.organizations.routes_controlled_retention import PurgeAcknowledgement, acknowledge, preview
from tests.test_contracts.test_controlled_parts import mark
from tests.test_contracts.test_timelapse_edit_publication import edit, run
from tests.test_contracts.test_timelapse_frame_namespace import opened
from tests.test_contracts.test_timelapse_frame_receipts import Interrupted
from tests.test_contracts.test_timelapse_route_activation import (
    activated, encoder, frame_writer, owned_runtime, prepared_source,
)


@pytest.fixture
def review_db(tmp_path):
    # The standard school fixture cannot mark its jobs for controlled retention.
    engine = create_database_engine(f"sqlite:///{tmp_path / 'capture.db'}")
    try:
        bootstrap_database(engine)
        with Session(engine) as db:
            db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(1,'Print team',TRUE)"))
            db.execute(text("INSERT INTO users(id,username,password_hash,role,is_active) "
                            "VALUES(3,'admin','fixture','admin',TRUE)"))
            db.commit()
            yield db
    finally:
        engine.dispose()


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

    def refused(identifier, version, reason):
        before = recording(engine, identifier)
        path = f'/timelapses/{identifier}'
        headers = {'Authorization': 'Bearer ' + token}
        detail = client.get(path, headers=headers)
        assert detail.status_code == 200
        assert detail.headers['ETag'] == f'"{version}"'
        response = client.delete(path, headers={**headers, 'If-Match': detail.headers['ETag']})
        assert response.status_code == 503, response.text
        assert response.json() == {'detail': 'Timelapse retirement refused: ' + reason}
        assert recording(engine, identifier) == before

    def check(status, count, reason, *, speed_copy=None):
        expected = (status, count, None)
        assert recording(engine, tid) == expected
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
        assert purge_due(engine, root) == 0
        assert recording(engine, tid) == expected
        with engine.connect() as db:
            rejected = db.execute(select(AuditLog.entity_id, AuditLog.details).where(
                AuditLog.action == 'controlled_part.purge_refused')).all()
            assert rejected == [(identifier, {'reason': reason}) for identifier in due]
        refused(tid, nonce, reason)
        if speed_copy:
            assert recording(engine, speed_copy['result_tid']) == ('encoding', 0, None)
            refused(speed_copy['result_tid'], speed_copy['result_nonce'], 'writer_active')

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

    @pytest.mark.parametrize('phase,reason', [
        ('private_created', 'writer_active'),
        ('admitted', 'phase_uncertain'),
    ])
    def test_private_frame_commit(self, frame_writer, review_db, monkeypatch, check_retirement, phase, reason):
        # B233: stuck for ever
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
        restart(frame_writer, engine)
        row = publication(engine, 'frame')
        assert (row['phase'], row['state'], row['reason_code']) == (phase, 'blocked', 'phase_uncertain')
        check_retirement('failed', 0, reason)
        assert output.read_bytes() == b''

    @pytest.mark.parametrize('damage', ['lost', 'altered'])
    def test_frame_damage_before_encode(self, frame_writer, review_db, check_retirement, caplog, damage):
        # B233: stuck for ever
        writer, tid, root, nonce = frame_writer
        assert writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        damage_frame(root, damage)
        self.finish_job(review_db)
        restart(frame_writer, review_db.get_bind())
        assert f'Timelapse {tid} encode refused: frame_mismatch' in caplog.messages
        check_retirement('capturing', 1, 'writer_active')

    @pytest.mark.parametrize('retry', [False, True], ids=['no-retry', 'new-binding'])
    def test_orphan_zero_frames(self, frame_writer, review_db, check_retirement, caplog, retry):
        # B233: stuck for ever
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
        if retry:
            check_retirement('failed', 0, 'phase_uncertain')
        else:
            assert f'Timelapse {tid} encode refused: frame_mismatch' in caplog.messages
            check_retirement('capturing', 0, 'writer_active')
        assert list(orphan.iterdir()) == []


@pytest.mark.parametrize('damage', ['lost', 'altered'])
def test_frame_damage_after_encode(prepared_source, frame_writer, check_retirement, damage):
    # B233: stuck for ever
    engine, root, _, _, _ = prepared_source
    damage_frame(root, damage)
    restart(frame_writer, engine)
    check_retirement('ready', 3, 'object_changed')
    assert next(root.glob('encode_*.mp4')).is_file()


@pytest.mark.parametrize('kind', ['trim', 'speed'])
@pytest.mark.parametrize('phase', ['admitted', 'private_created', 'worker_admitted'])
def test_early_edit(edit, frame_writer, monkeypatch, check_retirement, kind, phase):
    # B233: stuck for ever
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
    assert publication(engine, kind) == row
    with pytest.raises(service.EditUnavailable):
        run(edit, recipe=recipe)
    check_retirement('ready', 3, 'writer_active', speed_copy=row if kind == 'speed' else None)
