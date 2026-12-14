"""Real publication journals and media handles, with the existing synthetic codec."""
import os
from pathlib import Path
from importlib import import_module

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core.system_config_values import write_config_text
from core.timelapse_frame_retirement import SETTING, namespaces
from core.timelapse_publication_schema import publications, facts
from core.timelapse_recipes import make_recipe
from modules.archives import timelapse_frame_cleanup as cleanup
from modules.archives.timelapse_lifetime_action import retire_sealed_lifetime
from tests.test_contracts import test_timelapse_encoder_publication as codecs
from tests.test_contracts.test_timelapse_encoder_publication import encode, frame_writer, owned_runtime
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_timelapse_device_renumber import review_db, renumber
from tests.test_contracts.test_timelapse_edit_publication import edit, run
from tests.test_contracts.test_timelapse_edit_http import http_edit
from tests.test_contracts.test_timelapse_lifetime_action import credential
from tests.test_contracts.test_timelapse_lifetime_membership import prepare


pytestmark = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True,
)


def setting(db, value=True):
    write_config_text(db, SETTING, 'true' if value else 'false')
    db.commit()


@pytest.fixture
def encoder(frame_writer, review_db, monkeypatch):
    seed = codecs.seed_frames
    monkeypatch.setattr(codecs, 'seed_frames', lambda *args: seed(*args, numbers=(1, 2, 3)))
    return codecs.encoder.__wrapped__(frame_writer, review_db, monkeypatch)


def state(db):
    result = db.execute(select(namespaces.c.phase, namespaces.c.retiring_reason)).one()
    db.rollback()
    return tuple(result)


def ready(encoder, db):
    _, tid, root, _, _, _ = encoder
    nonce = db.execute(text('SELECT ownership_operation_id FROM timelapses WHERE id=:id'), {'id': tid}).scalar_one()
    db.rollback()
    return db.get_bind(), root, tid, {'id': 3, 'role': 'admin', 'group_id': 1, '_auth_kind': 'session_jwt'}, nonce


@pytest.fixture
def prepared_source(encoder, review_db):
    setting(review_db)
    assert encode(encoder)
    assert state(review_db) == ('retired', None)
    assert not list(encoder[2].glob('frames_*'))
    return ready(encoder, review_db)


def test_removes_only_frames_and_replay_checks_video(prepared_source, encoder):
    root = encoder[2]
    assert len(list(root.glob('publish_*'))) == 4
    assert encode(encoder) and len(encoder[-1]) == 1
    next(root.glob('encode_*')).write_bytes(b'changed')
    assert not encode(encoder)


def test_turning_on_never_reclaims_existing_video(encoder, review_db):
    assert encode(encoder)
    setting(review_db)
    cleanup.recover_removals(encoder[0].SessionLocal, encoder[2])
    assert encode(encoder)
    assert state(review_db) == ('bound', None)
    assert len(list(encoder[2].glob('frames_*/*.jpg'))) == 3


def test_outstanding_frames_preserve_all_sources(frame_writer, review_db, monkeypatch):
    value = codecs.encoder.__wrapped__(frame_writer, review_db, monkeypatch)
    setting(review_db)
    assert encode(value)
    assert state(review_db) == ('bound', 'writer_active')
    assert len(list(value[2].glob('frames_*/*.jpg'))) == 3


@pytest.mark.parametrize('fault', ['publication', 'status', 'ownership', 'job', 'retirement', 'video',
                                   'replaced', 'digest', 'link', 'unexpected', 'missing', 'namespace'])
def test_fresh_checks_fail_closed_after_publication(encoder, review_db, monkeypatch, fault):
    setting(review_db)
    root = encoder[2]
    folder = next(root.glob('frames_*'))
    frame = next(folder.glob('*.jpg'))
    original = encoder[4].EncodeJournal._advance
    expected = {}

    def damage(journal, identifier, before, target, **kwargs):
        result = original(journal, identifier, before, target, **kwargs)
        if target != 'complete':
            return result
        statements = {
            'publication': "UPDATE timelapse_publications SET phase='published',state='active',completed_at=NULL WHERE kind='encode'",
            'job': "UPDATE jobs SET status='printing' WHERE id=444",
            'ownership': "UPDATE print_files SET org_id=2 WHERE id=111",
            'status': "UPDATE timelapses SET status='failed'",
            'retirement': "UPDATE timelapses SET retirement_operation_id=ownership_operation_id",
        }
        if fault in statements:
            review_db.execute(text(statements[fault]))
            review_db.commit()
        elif fault == 'video':
            next(root.glob('encode_*')).write_bytes(b'bad')
        elif fault == 'replaced':
            frame.rename(root / 'old')
            frame.write_bytes((root / 'old').read_bytes())
        elif fault == 'digest':
            frame.write_bytes(b'x' * frame.stat().st_size)
        elif fault == 'link':
            os.link(frame, root / 'alias')
        elif fault == 'unexpected':
            (folder / 'unowned').write_bytes(b'unknown')
        elif fault == 'missing':
            frame.unlink()
        elif fault == 'namespace':
            folder.rename(root / 'held')
            folder.mkdir(mode=0o700)
        expected.update({p: p.read_bytes() for p in root.rglob('*') if p.is_file()})
        return result

    monkeypatch.setattr(encoder[4].EncodeJournal, '_advance', damage)
    assert encode(encoder)
    phase, reason = state(review_db)
    assert phase == 'bound' and reason
    assert expected and all(p.read_bytes() == data for p, data in expected.items())


@pytest.mark.parametrize('fault', ['video', 'last_frame', 'extra'])
def test_change_during_intent_commit_preserves_all_frames(encoder, review_db, monkeypatch, fault):
    setting(review_db)
    root = encoder[2]
    frames = sorted(root.glob('frames_*/*.jpg'))
    transition = cleanup._transition

    def change(journal, space, target, **kwargs):
        transition(journal, space, target, **kwargs)
        if target == 'retiring':
            path = {'last_frame': frames[-1], 'extra': frames[0].parent / 'extra',
                    'video': next(root.glob('encode_*'))}[fault]
            path.write_bytes(b'changed')

    monkeypatch.setattr(cleanup, '_transition', change)
    assert encode(encoder)
    phase, reason = state(review_db)
    assert phase == 'retiring' and reason
    assert all(p.exists() for p in frames)


class Crash(BaseException):
    pass


def interrupt(encoder, review_db, monkeypatch, boundary):
    setting(review_db)
    count = 0
    with monkeypatch.context() as patch:
        if boundary in ('intent', 'commit'):
            transition = cleanup._transition

            def cut(journal, space, target, **kwargs):
                transition(journal, space, target, **kwargs)
                if target == ('retiring' if boundary == 'intent' else 'retired'):
                    raise Crash()
            patch.setattr(cleanup, '_transition', cut)
        else:
            name, index = boundary.split('-')
            original = getattr(os, name)

            def cut(*args, **kwargs):
                nonlocal count
                result = original(*args, **kwargs)
                if state(review_db)[0] == 'retiring':
                    count += 1
                    if count == int(index):
                        raise Crash()
                return result
            patch.setattr(os, name, cut)
        with pytest.raises(Crash):
            encode(encoder)


@pytest.mark.parametrize('boundary', ['intent', 'unlink-1', 'unlink-2', 'unlink-3', 'fsync-1', 'rmdir-1', 'fsync-2', 'commit'])
def test_restart_at_each_durable_boundary(encoder, review_db, monkeypatch, boundary):
    interrupt(encoder, review_db, monkeypatch, boundary)
    setting(review_db, False)
    assert encode(encoder)
    from core.schema import bootstrap_database
    assert bootstrap_database(review_db.get_bind())['applied'] == []
    cleanup.recover_removals(encoder[0].SessionLocal, encoder[2])
    assert state(review_db) == ('retired', None)
    assert not list(encoder[2].glob('frames_*'))
    assert encode(encoder) and len(encoder[-1]) == 1


def test_changed_entry_stops_recovery_and_delete(encoder, review_db, monkeypatch):
    from modules.archives.timelapse_retirement import RetirementUnavailable
    interrupt(encoder, review_db, monkeypatch, 'unlink-1')
    root = encoder[2]
    next(root.glob('frames_*/*.jpg')).write_bytes(b'foreign')
    cleanup.recover_removals(encoder[0].SessionLocal, root)
    assert state(review_db) == ('retiring', 'frame_mismatch')
    with pytest.raises(RetirementUnavailable):
        prepare(ready(encoder, review_db))
    assert len(list(root.glob('frames_*/*.jpg'))) == 2
    assert not encode(encoder)


@pytest.mark.parametrize('boundary', ['intent', 'unlink-1', 'unlink-3', 'rmdir-1'])
def test_delete_during_interrupted_removal(encoder, review_db, monkeypatch, boundary):
    interrupt(encoder, review_db, monkeypatch, boundary)
    value = ready(encoder, review_db)
    engine, root, tid, _, nonce = value
    assert prepare(value).created
    assert retire_sealed_lifetime(engine, root, tid, credential(engine), expected_nonce=nonce).state == 'complete'
    assert state(review_db) == ('retired', None)
    assert not list(root.glob('frames_*')) and not list(root.glob('*.mp4'))


def test_delete_http(http_edit):
    client, _, tid, nonce, token = http_edit
    response = client.delete(f'/timelapses/{tid}', headers={'Authorization': 'Bearer ' + token, 'If-Match': '"' + nonce + '"'})
    assert response.status_code == 204, response.text


def test_retention(prepared_source):
    from tests.test_contracts.test_controlled_parts_retention import mark, purge_due
    engine, root, tid, _, _ = prepared_source
    mark(engine, tid)
    assert purge_due(engine, root) == 1
    assert not list(root.glob('*.mp4'))


def test_term_retirement(prepared_source, monkeypatch):
    from tests.test_contracts.test_term_retention_media import test_real_media_retirement_and_idempotent_receipt
    test_real_media_retirement_and_idempotent_receipt(prepared_source, monkeypatch)


@pytest.mark.parametrize('kind', ['speed', 'trim'])
def test_edit_video_with_removed_frames(edit, kind):
    receipt = run(edit, recipe=make_recipe('speed', multiplier=.5) if kind == 'speed' else None)
    assert receipt['playback_available'] and receipt['frame_count'] == (6 if kind == 'speed' else 3)


@pytest.mark.parametrize('retired', [True, False])
def test_unrelated_delete_after_inode_reuse(encoder, review_db, retired):
    from core.timelapse_request_budget import VerificationBudget
    from modules.archives.timelapse_lifetime_prepare import prepare_request_lifetime_retirement
    from modules.archives.timelapse_retirement import RetirementUnavailable
    writer, _, root, old, _, _ = encoder
    setting(review_db, retired)
    assert encode(encoder)
    engine = review_db.get_bind()
    review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,print_file_id,charged_to_org_id,status) "
                           "VALUES(445,'Next print',77,111,1,'printing')"))
    review_db.commit()
    ticket = writer.get_or_create_timelapse(review_db, 77, 445, return_ticket=True)
    tid, nonce = ticket.timelapse_id, ticket.nonce
    assert writer.capture_frame(77, tid, nonce=nonce, job_id=445)
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=445"))
    review_db.commit()
    assert not writer.encode_timelapse(tid, printer_id=77, nonce=nonce, job_id=445)
    # Model an allocator reusing a freed inode, leaving all new file facts real.
    prior = review_db.execute(select(publications).where(publications.c.source_nonce == old,
                               publications.c.frame_number == 1)).mappings().one()
    inode = review_db.scalar(select(facts.c.inode).join(publications).where(
        publications.c.source_nonce == nonce, facts.c.role == 'output'))
    review_db.execute(facts.update().where(
        ((facts.c.operation_id == prior['operation_id']) & facts.c.role.in_(('private_creation', 'output'))) |
        ((facts.c.relative_path == prior['destination_path']) & (facts.c.role == 'source'))).values(inode=inode))
    review_db.commit()
    evidence = credential(engine)
    def admit():
        return prepare_request_lifetime_retirement(engine, root, tid, evidence, expected_nonce=nonce,
                                                   budget=VerificationBudget())
    if retired:
        assert admit().created
        assert retire_sealed_lifetime(engine, root, tid, evidence, expected_nonce=nonce).state == 'complete'
        assert encode(encoder)
    else:
        with pytest.raises(RetirementUnavailable) as error:
            admit()
        assert error.value.reason == 'shared_workspace'


@pytest.mark.parametrize('complete', [True, False])
def test_upgrade_sealed_plan_unchanged(monkeypatch, native_engine, complete):
    from core.schema import bootstrap
    from core.schema.migrator import apply_dedicated_python_migration
    from modules.system.backup_service import validate_database
    from tests.test_contracts.test_timelapse_bootstrap_validation import seed, phase_fixture, seed_sealed_retirement
    migration = import_module('core.schema.migrations.090_timelapse_frame_retirement')
    engine = native_engine
    sqlite = engine.dialect.name == 'sqlite'
    with monkeypatch.context() as patch:
        def through_089(target, module):
            return False if module == migration.__name__ else apply_dedicated_python_migration(target, module)
        patch.setattr(bootstrap, 'apply_dedicated_python_migration', through_089)
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, namespaces.name,
                      bootstrap.RAW_REQUIRED_COLUMNS[namespaces.name] - {'retiring_reason'})
        bootstrap.bootstrap_database(engine)
    seed(engine)
    phase_fixture(engine, 'complete')
    def snapshot(db):
        return [db.exec_driver_sql('SELECT * FROM ' + table).all() for table in (
            'timelapse_retirement_lifetime_bindings', 'timelapse_retirement_objects',
            'timelapse_retirement_members', 'timelapse_frame_bindings', 'timelapse_publications')]
    with engine.begin() as db:
        seed_sealed_retirement(db, complete=complete)
        old = snapshot(db)
    if sqlite:
        validate_database(Path(engine.url.database))
    assert bootstrap.bootstrap_database(engine)['applied'] == [migration.MIGRATION_ID]
    assert bootstrap.bootstrap_database(engine)['applied'] == []
    with engine.begin() as db:
        assert snapshot(db) == old
        if sqlite:
            assert db.exec_driver_sql('PRAGMA foreign_key_check').first() is None
        assert db.execute(select(namespaces.c.retiring_reason)).scalars().all() == [None, None]
    if sqlite:
        validate_database(Path(engine.url.database))


def test_report_actual_storage_and_limit(encoder, review_db, monkeypatch):
    from modules.archives import timelapse_frame_storage as storage
    root = encoder[2]
    size = sum(p.stat().st_size for p in root.glob('frames_*/*.jpg'))
    assert storage.frame_storage(review_db, root)['capturing'] == dict(count=3, bytes=size)
    review_db.rollback()
    assert encode(encoder)
    before = {p: p.stat().st_mtime_ns for p in root.rglob('*')}
    report = storage.frame_storage(review_db, root)
    assert report['ready'] == dict(count=3, bytes=size)
    assert not report['partial'] and not report['issues']
    assert {p: p.stat().st_mtime_ns for p in root.rglob('*')} == before
    monkeypatch.setattr(storage, 'MAX_OBJECTS', 3)
    report = storage.frame_storage(review_db, root)
    assert report['partial'] and report['ready']['count'] == 2


def test_report_counts_original_frames_after_trim(encoder, review_db, monkeypatch):
    from modules.archives.timelapse_frame_storage import frame_storage
    assert encode(encoder)
    editor = edit.__wrapped__(ready(encoder, review_db), monkeypatch)
    receipt = run(editor, recipe=make_recipe('trim', start_seconds=0, end_seconds=.04))
    assert receipt['frame_count'] < 3
    report = frame_storage(review_db, encoder[2])
    assert report['ready']['count'] == 3
    assert not report['issues']


def test_report_failed_and_unknown_entries(frame_writer, review_db):
    from modules.archives.timelapse_frame_storage import frame_storage
    writer, tid, root, nonce = frame_writer
    assert writer.capture_frame(77, tid, nonce=nonce, job_id=444)
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
    review_db.commit()
    assert not writer.encode_timelapse(tid, printer_id=77, nonce=nonce, job_id=444)
    assert frame_storage(review_db, root)['failed']['count'] == 1
    folder = next(root.glob('frames_*'))
    (folder / 'foreign.jpg').symlink_to(next(folder.glob('*.jpg')))
    report = frame_storage(review_db, root)
    assert report['attention']['count'] == 1 and report['issues'][0]['id'] == tid
    assert (folder / 'foreign.jpg').is_symlink()


def test_report_retiring_reason(encoder, review_db, monkeypatch):
    from modules.archives.timelapse_frame_storage import frame_storage
    interrupt(encoder, review_db, monkeypatch, 'unlink-1')
    (next(encoder[2].glob('frames_*')) / 'unexpected').touch()
    cleanup.recover_removals(encoder[0].SessionLocal, encoder[2])
    report = frame_storage(review_db, encoder[2])
    assert report['attention']['count'] == 2
    assert report['issues'] == [{'id': encoder[1], 'reason': 'The saved frames could not be verified.'}]


def test_platform_admin_setting_and_manual_report(review_db, monkeypatch, tmp_path):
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
    root = tmp_path / 'absent'
    monkeypatch.setattr(routes, 'TIMELAPSE_ROOT', root)
    url = '/config/timelapse-frames'
    with TestClient(app) as client:
        assert client.get(url).status_code == 403
        assert client.put(url, json={'remove_frames': True}).status_code == 403
        assert client.get(url + '/storage').status_code == 403
        principal['group_id'] = None
        assert client.get(url).json() == {'remove_frames': False}
        assert client.put(url, json={'remove_frames': 'true'}).status_code == 422
        assert client.put(url, json={'remove_frames': True}).status_code == 200
        assert client.get(url).json() == {'remove_frames': True}
        assert client.get(url + '/storage').json()['ready'] == {'count': 0, 'bytes': 0}
        assert not root.exists()


@pytest.mark.parametrize('before,after', [('bound', 'retired'), ('retiring', 'bound'), ('retired', 'retiring')])
def test_namespace_cannot_skip_or_reverse_removal(encoder, review_db, before, after):
    from sqlalchemy.exc import IntegrityError
    if before != 'bound':
        review_db.execute(namespaces.update().values(phase='retiring'))
    if before == 'retired':
        review_db.execute(namespaces.update().values(phase='retired'))
    with pytest.raises(IntegrityError):
        review_db.execute(namespaces.update().values(phase=after))
    review_db.rollback()


def test_recovery_after_remount(encoder, review_db, monkeypatch):
    interrupt(encoder, review_db, monkeypatch, 'unlink-1')
    renumber(monkeypatch, encoder[2])
    cleanup.recover_removals(encoder[0].SessionLocal, encoder[2])
    assert state(review_db) == ('retired', None)
    assert encode(encoder)


@pytest.mark.parametrize('boundary', ['retiring', 'retired'])
def test_commit_ack_lost(encoder, review_db, monkeypatch, boundary):
    setting(review_db)
    commit = Session.commit
    fired = []

    def ack(db):
        phase = db.scalar(select(namespaces.c.phase))
        commit(db)
        if not fired and phase == boundary:
            fired.append(True)
            raise RuntimeError('commit acknowledged late')

    monkeypatch.setattr(Session, 'commit', ack)
    assert encode(encoder) and fired
    cleanup.recover_removals(encoder[0].SessionLocal, encoder[2])
    assert state(review_db) == ('retired', None)
    assert encode(encoder) and len(encoder[-1]) == 1
