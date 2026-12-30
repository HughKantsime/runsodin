"""Real publication journals and media handles, with the existing synthetic codec."""
import os
from pathlib import Path
from importlib import import_module
from itertools import count
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core.system_config_values import write_config_text
from core.timelapse_frame_retirement import SETTING, namespaces
from core.timelapse_ownership_schema import anchors
from core.timelapse_publication_schema import publications, facts, versions
from core.timelapse_recipes import make_recipe
from modules.archives import timelapse_frame_cleanup as cleanup
from modules.archives.timelapse_frame_storage import frame_storage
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
    # The ready commit already journaled intent before the injected change.
    assert phase == 'retiring' and reason
    assert expected and all(p.read_bytes() == data for p, data in expected.items())


@pytest.mark.parametrize('fault', ['video', 'last_frame', 'extra'])
def test_change_during_intent_commit_preserves_all_frames(encoder, review_db, monkeypatch, fault):
    setting(review_db)
    root = encoder[2]
    frames = sorted(root.glob('frames_*/*.jpg'))
    transition = cleanup._transition

    def change(journal, db, space, target):
        transition(journal, db, space, target)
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
            commit = Session.commit

            def cut(db):
                phase = db.scalar(select(namespaces.c.phase))
                complete = db.scalar(select(publications.c.phase).where(publications.c.kind == 'encode'))
                commit(db)
                if (boundary == 'intent' and complete == 'complete') or (boundary == 'commit' and phase == 'retired'):
                    raise Crash()
            patch.setattr(Session, 'commit', cut)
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
    if boundary == 'intent':
        assert state(review_db) == ('retiring', None)
        assert review_db.scalar(text('SELECT status FROM timelapses')) == 'ready'
        assert len(list(encoder[2].glob('frames_*/*.jpg'))) == 3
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
    from core import timelapse_digest, timelapse_drain_fs, timelapse_request_budget, timelapse_staging_fs
    from modules.archives import timelapse_lifetime_action, timelapse_recovery_evidence

    interrupt(encoder, review_db, monkeypatch, boundary)
    value = ready(encoder, review_db)
    engine, root, tid, _, nonce = value
    # Preparation and retirement share deadlines with their filesystem checks.
    # Exercise the crash boundary independently of time spent waiting on the DB.
    # It still advances a little per reading, so a loop that never ends reaches its deadline.
    ticks = count()
    clock = SimpleNamespace(monotonic=lambda: 100.0 + next(ticks) / 10000)
    for module in (timelapse_recovery_evidence, timelapse_digest, timelapse_request_budget,
                   timelapse_staging_fs, timelapse_drain_fs, timelapse_lifetime_action):
        monkeypatch.setattr(module, 'time', clock)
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
    migration = import_module('core.schema.migrations.091_timelapse_frame_retirement')
    engine = native_engine
    sqlite = engine.dialect.name == 'sqlite'
    with monkeypatch.context() as patch:
        def through_089(target, module):
            return False if module == migration.__name__ or '092_' in module else apply_dedicated_python_migration(target, module)
        patch.setattr(bootstrap, 'apply_dedicated_python_migration', through_089)
        patch.setattr(bootstrap, 'RAW_REQUIRED_TABLES', bootstrap.RAW_REQUIRED_TABLES - {'timelapse_leftovers'})
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'timelapse_leftovers')
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'timelapse_publications', frozenset(publications.c.keys()))
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, namespaces.name,
                      bootstrap.RAW_REQUIRED_COLUMNS[namespaces.name] - {'retiring_reason'})
        bootstrap.bootstrap_database(engine)
    seed(engine)
    phase_fixture(engine, 'complete')
    def snapshot(db):
        return [db.execute(select(publications)).all()] + [db.exec_driver_sql('SELECT * FROM ' + table).all() for table in (
            'timelapse_retirement_lifetime_bindings', 'timelapse_retirement_objects',
            'timelapse_retirement_members', 'timelapse_frame_bindings')]
    with engine.begin() as db:
        seed_sealed_retirement(db, complete=complete)
        old = snapshot(db)
    if sqlite:
        validate_database(Path(engine.url.database))
    assert bootstrap.bootstrap_database(engine)['applied'] == [migration.MIGRATION_ID, 'python:092-timelapse-publication-recovery']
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
    assert encode(encoder)
    editor = edit.__wrapped__(ready(encoder, review_db), monkeypatch)
    receipt = run(editor, recipe=make_recipe('trim', start_seconds=0, end_seconds=.04))
    assert receipt['frame_count'] < 3
    report = frame_storage(review_db, encoder[2])
    assert report['ready']['count'] == 3
    assert not report['issues']


def test_report_failed_and_unknown_entries(frame_writer, review_db):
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


@pytest.mark.parametrize('final', [False, True])
def test_policy_read_in_ready_transaction(encoder, review_db, monkeypatch, final):
    setting(review_db, not final)
    module = encoder[4]
    audit = module.log_audit

    def change(db, *args):
        audit(db, *args)
        assert db.scalar(text('SELECT status FROM timelapses')) == 'ready'
        write_config_text(db, SETTING, 'true' if final else 'false')

    monkeypatch.setattr(module, 'log_audit', change)
    assert encode(encoder)
    assert state(review_db) == ('retired' if final else 'bound', None)
    assert len(list(encoder[2].glob('frames_*/*.jpg'))) == (0 if final else 3)


@pytest.mark.parametrize('failure', ['intent_write', 'commit'])
def test_rollback_of_completion_also_rolls_back_intent(encoder, review_db, monkeypatch, failure):
    setting(review_db)
    commit = Session.commit

    def cut(db):
        if db.scalar(select(namespaces.c.phase)) == 'retiring':
            raise Crash()
        commit(db)

    def fail_write(*args):
        raise RuntimeError('intent write failed')

    with monkeypatch.context() as patch:
        if failure == 'intent_write':
            patch.setattr(cleanup, '_transition', fail_write)
            assert not encode(encoder)
        else:
            patch.setattr(Session, 'commit', cut)
            with pytest.raises(Crash):
                encode(encoder)
    assert state(review_db) == ('bound', None)
    assert review_db.scalar(text('SELECT status FROM timelapses')) == 'encoding'
    review_db.rollback()
    assert len(list(encoder[2].glob('frames_*/*.jpg'))) == 3
    assert encode(encoder)
    assert state(review_db) == ('retired', None)


def test_frame_changed_before_ready_commit_refuses_intent(encoder, review_db, monkeypatch):
    setting(review_db)
    frames = sorted(encoder[2].glob('frames_*/*.jpg'))
    advance = encoder[4].EncodeJournal._advance

    def damage(journal, identifier, before, target, **kwargs):
        if target == 'complete':
            frames[-1].write_bytes(b'changed')
        return advance(journal, identifier, before, target, **kwargs)

    monkeypatch.setattr(encoder[4].EncodeJournal, '_advance', damage)
    assert encode(encoder)
    assert state(review_db) == ('bound', 'frame_mismatch')
    assert all(p.exists() for p in frames)


@pytest.mark.parametrize('swap', [False, True])
def test_unlink_holds_verified_descriptor_and_rechecks_name(encoder, review_db, monkeypatch, swap):
    setting(review_db)
    frame = sorted(encoder[2].glob('frames_*/*.jpg'))[0]
    inode = frame.stat().st_ino
    original_stat, original_unlink = os.stat, os.unlink
    finish = cleanup._finish
    observed = []

    def watch(*args):
        def check(name, **kwargs):
            result = original_stat(name, **kwargs)
            if name == frame.name and not observed:
                observed.append('checked')
                if swap:
                    frame.rename(encoder[2] / 'original')
                    frame.write_bytes(b'replacement')
            return result

        def unlink(name, **kwargs):
            if name == frame.name:
                assert os.fstat(opened[0]).st_ino == inode
                observed.append('open')
            original_unlink(name, **kwargs)

        opened = []
        original_open = os.open

        def track(name, *args, **kwargs):
            fd = original_open(name, *args, **kwargs)
            if name == frame.name:
                opened.append(fd)
            return fd

        with monkeypatch.context() as patch:
            patch.setattr(os, 'open', track)
            patch.setattr(os, 'stat', check)
            patch.setattr(os, 'unlink', unlink)
            finish(*args)

    monkeypatch.setattr(cleanup, '_finish', watch)
    assert encode(encoder)
    if swap:
        assert observed == ['checked']
        assert state(review_db) == ('retiring', 'frame_mismatch')
        assert frame.read_bytes() == b'replacement'
        assert len(list(frame.parent.glob('*.jpg'))) == 3
    else:
        assert observed == ['checked', 'open']
        assert state(review_db) == ('retired', None)


@pytest.mark.parametrize('during_capture', [False, True])
def test_remount_before_encode_reports_and_removes_frames(frame_writer, review_db, monkeypatch, during_capture):
    writer, tid, root, nonce = frame_writer

    def capture(*args):
        assert writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        if during_capture:
            renumber(monkeypatch, root)
        assert writer.capture_frame(77, tid, nonce=nonce, job_id=444)
        if not during_capture:
            renumber(monkeypatch, root)

    monkeypatch.setattr(codecs, 'seed_frames', capture)
    value = codecs.encoder.__wrapped__(frame_writer, review_db, monkeypatch)
    size = sum(p.stat().st_size for p in root.glob('frames_*/*.jpg'))
    report = frame_storage(review_db, root)
    assert report['capturing'] == dict(count=2, bytes=size) and not report['issues']
    setting(review_db)
    assert encode(value)
    assert state(review_db) == ('retired', None)
    assert not list(root.glob('frames_*'))


@pytest.mark.parametrize('kind', ['speed', 'trim'])
def test_recovery_after_edit(encoder, review_db, monkeypatch, kind):
    interrupt(encoder, review_db, monkeypatch, 'unlink-1')
    editor = edit.__wrapped__(ready(encoder, review_db), monkeypatch)
    recipe = make_recipe('speed', multiplier=.5) if kind == 'speed' else make_recipe('trim', start_seconds=0, end_seconds=.04)
    receipt = run(editor, recipe=recipe)
    assert receipt['playback_available']
    videos = {p: p.read_bytes() for p in encoder[2].glob('*.mp4')}
    cleanup.recover_removals(encoder[0].SessionLocal, encoder[2])
    assert state(review_db) == ('retired', None)
    assert not list(encoder[2].glob('frames_*'))
    assert all(path.read_bytes() == data for path, data in videos.items())


def test_recovery_only_selects_complete_encode(encoder, review_db, monkeypatch):
    interrupt(encoder, review_db, monkeypatch, 'unlink-1')
    completed = review_db.execute(select(publications).where(publications.c.kind == 'encode')).mappings().one()
    owner = review_db.execute(select(anchors).where(anchors.c.operation_id == completed['result_nonce'])).mappings().one()
    failed, result = '0' * 32, '1' * 32
    path = 'encode_' + failed + '.mp4'
    review_db.execute(anchors.insert().values(**dict(owner, operation_id=result, filename=path)))
    review_db.execute(versions.insert().values(version_nonce=result, lifetime_nonce=encoder[3]))
    review_db.execute(publications.insert().values(**dict(completed, operation_id=failed, result_nonce=result,
        private_directory='publish_' + failed, destination_path=path, phase='admitted', state='blocked',
        reason_code='phase_uncertain', published_ctime_ns=None, completed_at=None)))
    review_db.commit()
    next(encoder[2].glob('frames_*/*.jpg')).write_bytes(b'changed')
    attempted = []
    remove = cleanup.remove_frames

    def record(journal, identifier):
        attempted.append(identifier)
        remove(journal, identifier)

    monkeypatch.setattr(cleanup, 'remove_frames', record)
    cleanup.recover_removals(encoder[0].SessionLocal, encoder[2])
    assert attempted == [completed['operation_id']]
    assert state(review_db) == ('retiring', 'frame_mismatch')


def test_report_counts_uncommitted_jpeg(encoder, review_db):
    root = encoder[2]
    frames = list(root.glob('frames_*/*.jpg'))
    review_db.execute(publications.update().where(publications.c.frame_number == 2)
                      .values(phase='publish_pending', state='active', published_ctime_ns=None, completed_at=None))
    review_db.commit()
    report = frame_storage(review_db, root)
    assert report['attention'] == dict(count=3, bytes=sum(p.stat().st_size for p in frames))
    assert report['issues'][0]['id'] == encoder[1]


@pytest.fixture
def ordered_namespaces(monkeypatch):
    from types import SimpleNamespace
    from uuid import UUID
    from modules.archives import timelapse_frame_namespace

    # The report visits namespaces in ID order, independent of job order.
    ids = iter([UUID(int=1), UUID(int=2)])
    monkeypatch.setattr(timelapse_frame_namespace, 'uuid', SimpleNamespace(uuid4=ids.__next__))


@pytest.mark.parametrize('change', ['first_frame', 'next_frame', 'retire'])
def test_report_while_inspecting_another_folder(ordered_namespaces, encoder, review_db, monkeypatch, change):
    writer, _, root, _, _, _ = encoder
    review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,print_file_id,charged_to_org_id,status) "
                           "VALUES(445,'Next print',77,111,1,'printing')"))
    review_db.commit()
    ticket = writer.get_or_create_timelapse(review_db, 77, 445, return_ticket=True)
    if change != 'first_frame':
        for _ in range(2):
            assert writer.capture_frame(77, ticket.timelapse_id, nonce=ticket.nonce, job_id=445)
    if change == 'retire':
        review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=445"))
        setting(review_db)
    stat = os.stat
    changed = []

    def inspect(name, **kwargs):
        if name == 'frame_000001.jpg' and not changed:
            changed.append(False)
            if change == 'retire':
                changed[0] = writer.encode_timelapse(ticket.timelapse_id, printer_id=77, nonce=ticket.nonce, job_id=445)
            else:
                changed[0] = writer.capture_frame(77, ticket.timelapse_id, nonce=ticket.nonce, job_id=445)
        return stat(name, **kwargs)

    monkeypatch.setattr(os, 'stat', inspect)
    report = frame_storage(review_db, root)
    assert changed == [True]
    assert len(list(root.glob('frames_*/*.jpg'))) == {'first_frame': 4, 'next_frame': 6, 'retire': 3}[change]
    assert report['capturing']['count'] == (6 if change == 'next_frame' else 3)
    assert report['ready'] == dict(count=0, bytes=0)
    assert report['attention'] == dict(count=0, bytes=0)
    assert not report['issues'] and not report['partial']
