"""Deletion of restored recordings uses the sealed journal and exact live receipts."""
import json
import os
import shutil
from contextlib import contextmanager

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core.timelapse_recipes import make_recipe
from core.timelapse_media_errors import RetirementUnavailable
from core.timelapse_request_budget import VerificationBudget
from modules.archives.timelapse_lifetime_prepare import prepare_request_lifetime_retirement
from modules.archives.timelapse_removal import confirmations
from tests.test_contracts.test_timelapse_device_renumber import (
    activated, edit, encode, encoder, frame_writer, mark, native_engine, owned_postgres,
    owned_runtime, pg_engine, prepared_source, purge_due, pytestmark, renumber, review_db, run,
)
from tests.test_contracts.test_timelapse_reads_by_content import copy_tree, other_owner
from tests.test_contracts.test_timelapse_lifetime_action import credential

CONFIRM = '/timelapses/confirm-folder'


def headers(case):
    return {'Authorization': 'Bearer ' + case[-1]}


def remove(case, tid=None, nonce=None):
    return case[0].delete(f'/timelapses/{tid or case[3]}', headers={
        **headers(case), 'If-Match': f'"{nonce or case[4]}"'})


def offer(case):
    client, engine = case[:2]
    with engine.begin() as db:
        db.execute(text('UPDATE users SET group_id=NULL WHERE id=3'))
    page = client.post('/timelapses/recheck-facts', json={'all_ready': True}, headers=headers(case))
    assert page.status_code == 200, page.text
    assert len(page.json().get('folders', [])) == 1, page.json()
    folder = page.json()['folders'][0]
    assert folder.pop('folder') == str(case[2])
    return folder


def confirm(case):
    body = offer(case)
    response = case[0].post(CONFIRM, headers=headers(case), json=body)
    assert response.status_code == 200, response.text
    conflict = case[0].post(CONFIRM, headers=headers(case), json=body)
    assert conflict.status_code == 409
    assert conflict.json() == {'detail': 'Someone already confirmed this folder. Reload the page.'}


def prepare(case):
    _, engine, root, tid, nonce, _ = case
    prepare_request_lifetime_retirement(engine, root, tid, credential(engine), expected_nonce=nonce,
                                        budget=VerificationBudget())


def restore_disk(root, monkeypatch):
    """Keep the mount root inode, replace every child (including .locks) and change device."""
    before = root.stat()
    old = root.with_name('old-disk')
    old.mkdir(mode=before.st_mode)
    for child in root.iterdir():
        child.rename(old / child.name)
    shutil.copytree(old, root, dirs_exist_ok=True)
    renumber(monkeypatch, root)
    assert root.stat().st_ino == before.st_ino and root.stat().st_dev != before.st_dev
    assert (root / '.locks').stat().st_ino != (old / '.locks').stat().st_ino


@contextmanager
def third_folder(root, monkeypatch):
    # Keep the confirmed copy intact while replacing the original disk's contents.
    remount_original(root)
    with monkeypatch.context() as patch:
        restore_disk(root, patch)
        yield
    root.rename(root.with_name('third'))
    root.with_name('copy').rename(root)


@pytest.mark.parametrize('retention', [False, True])
def test_same_root_inode_requires_matching_confirmation(activated, monkeypatch, retention):
    _, engine, root, tid, *_ = activated
    restore_disk(root, monkeypatch)
    if retention:
        mark(engine, tid)
        with engine.begin() as db:
            db.execute(text('INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(1,3)'))
    before = {p: p.read_bytes() for p in [*root.glob('*.mp4'), *root.glob('frames_*/*.jpg')]}

    def refused():
        if retention:
            assert purge_due(engine, root) == 0
        else:
            assert remove(activated).status_code == 409
        assert {p: p.read_bytes() for p in before} == before
        with engine.connect() as db:
            assert not db.scalar(text('SELECT 1 FROM timelapse_retirements'))

    refused()
    confirm(activated)
    with engine.begin() as db:
        row = db.execute(select(confirmations)).one()
        assert row.root_inode == row.live_inode
        db.execute(confirmations.update().values(superseded_at=row.confirmed_at))
    refused()
    with engine.begin() as db:
        db.execute(confirmations.update().values(superseded_at=None, live_inode=row.live_inode + 1))
    refused()
    with engine.begin() as db:
        db.execute(confirmations.update().values(live_inode=row.live_inode))
        db.execute(confirmations.update().values(locks_inode=row.locks_inode + 1))
    refused()
    with engine.begin() as db:
        db.execute(confirmations.update().values(locks_inode=row.locks_inode))
    if retention:
        assert purge_due(engine, root) == 1
    else:
        assert remove(activated).status_code == 204
    assert not any(p.exists() for p in before)


@pytest.mark.parametrize('phase', ['prepare', 'stage'])
def test_unnamed_manifest_error_keeps_pins(activated, monkeypatch, phase):
    from core.timelapse_manifest import ManifestUnavailable
    from modules.archives import timelapse_lifetime_prepare, timelapse_lifetime_action
    from modules.archives.timelapse_removal import removal_notices
    _, engine, root, tid, nonce, _ = activated
    copy_tree(root)
    confirm(activated)
    prepare(activated)
    mark(engine, tid)
    with engine.connect() as db:
        pending = json.loads(db.scalar(select(confirmations.c.pending)))
        assert nonce in pending

    def unavailable(*args, **kwargs):
        raise ManifestUnavailable

    with monkeypatch.context() as patch:
        if phase == 'prepare':
            patch.setattr(timelapse_lifetime_prepare, 'capture_evidence', unavailable)
        else:
            patch.setattr(timelapse_lifetime_action, 'verify_action', unavailable)
        assert purge_due(engine, root) == 0
    with Session(engine) as db:
        assert not removal_notices(db)
        assert json.loads(db.scalar(select(confirmations.c.pending))) == pending
        assert db.scalar(text('SELECT reason_code FROM timelapse_retirements')) is None
    assert purge_due(engine, root) == 1


@pytest.mark.parametrize('copied', [False, True])
def test_unreadable_member_facts(activated, monkeypatch, copied):
    from core.timelapse_manifest import ManifestUnavailable
    from modules.archives import timelapse_lifetime_prepare as service
    from modules.archives.timelapse_removal import removal_notices
    _, engine, root, tid, nonce, _ = activated
    if copied:
        copy_tree(root)
        confirm(activated)
        prepare(activated)
        mark(engine, tid)
    video = next(root.glob('encode_*.mp4'))
    facts = service._facts

    def unreadable(path, info):
        if path == video.name:
            raise ManifestUnavailable
        return facts(path, info)

    with monkeypatch.context() as patch:
        patch.setattr(service, '_facts', unreadable)
        if copied:
            assert purge_due(engine, root) == 0
            with Session(engine) as db:
                assert removal_notices(db)[0]['kind'] == 'removal_unverified'
                assert set(json.loads(db.scalar(select(confirmations.c.pending)))) == {'retry:' + nonce}
        else:
            response = remove(activated)
            assert response.status_code == 409
            assert response.json()['detail']['leftovers'] == [
                dict(relative_path=video.name, byte_count=video.stat().st_size, reason='object_changed')]
    assert video.exists()
    if copied:
        assert purge_due(engine, root) == 1
    else:
        assert remove(activated).status_code == 204


def test_delete_and_original_journal(activated, monkeypatch):
    client, engine, root, tid, nonce, _ = activated
    old = next(root.glob('encode_*.mp4')).stat()
    old_root = root.stat()
    copy_tree(root, mtime=True)
    confirm(activated)
    renumber(monkeypatch, root)
    prepare(activated)
    with engine.connect() as db:
        row = db.execute(select(confirmations)).one()
        assert (row.root_inode, row.live_inode, row.locks_inode, row.actor_id) == (
            old_root.st_ino, root.stat().st_ino, (root / '.locks').stat().st_ino, 3)
        assert db.execute(text("SELECT actor_user_id FROM audit_logs WHERE action='timelapse.folder_confirmed'")).scalar_one() == 3
        assert db.execute(text("SELECT root_inode FROM timelapse_retirements")).scalar_one() == old_root.st_ino
        assert db.execute(text("SELECT inode FROM timelapse_retirement_parents WHERE relative_path=''")).scalar_one() == old_root.st_ino
        assert tuple(db.execute(text("SELECT inode,mtime_ns,ctime_ns FROM timelapse_retirement_objects "
                                     "WHERE relative_path LIKE 'encode_%'")).one()) == (old.st_ino, old.st_mtime_ns, old.st_ctime_ns)
    result = remove(activated)
    assert result.status_code == 204, result.text
    assert remove(activated).status_code == 204
    assert not list(root.glob('*.mp4')) and not list(root.glob('frames_*')) and not list(root.glob('publish_*'))
    from core.schema import bootstrap_database
    assert bootstrap_database(engine)['applied'] == []
    with engine.connect() as db:
        assert db.execute(select(confirmations.c.pending)).scalar_one() == '{}'
        assert db.execute(text("SELECT count(*) FROM timelapse_retirement_moves WHERE verified_ctime_ns IS NULL")).scalar_one() == 0


def test_retention(activated):
    _, engine, root, tid, *_ = activated
    copy_tree(root)
    confirm(activated)
    mark(engine, tid)
    assert purge_due(engine, root) == 1
    assert not list(root.glob('*.mp4'))


@pytest.mark.parametrize('failure', ['io', 'manifest', 'busy'])
def test_retention_retries_temporary_failures(activated, monkeypatch, failure):
    from core.timelapse_manifest import ManifestUnavailable
    from core.timelapse_media_lock import acquire_media_guard
    from modules.archives import timelapse_lifetime_prepare as service
    from modules.archives.timelapse_removal import removal_notices
    _, engine, root, tid, *_ = activated
    copy_tree(root)
    confirm(activated)
    mark(engine, tid)
    if failure == 'busy':
        with acquire_media_guard(root, tid):
            assert purge_due(engine, root) == 0
    else:
        def unavailable(*args):
            raise OSError if failure == 'io' else ManifestUnavailable

        with monkeypatch.context() as patch:
            patch.setattr(service, 'capture_evidence', unavailable)
            assert purge_due(engine, root) == 0
    with Session(engine) as db:
        assert not removal_notices(db)
        assert not db.scalar(text("SELECT 1 FROM timelapse_leftovers WHERE state='attention'"))
    assert purge_due(engine, root) == 1
    with Session(engine) as db:
        assert not removal_notices(db)


@pytest.mark.parametrize('missing', ['digest', 'fact'])
def test_copy_never_adopts_a_live_digest(activated, monkeypatch, missing):
    from modules.archives import timelapse_lifetime_prepare as service
    _, engine, root, *_ = activated
    copy_tree(root)
    confirm(activated)
    original_links = service._links
    original_rows = service._bounded

    def incomplete_rows(db, table, condition=None):
        rows = original_rows(db, table, condition)
        if table is service.publication_facts:
            next(r for r in rows if r['role'] == 'output')['digest_sha256'] = None
        return rows

    def incomplete_links(inv):
        links, expected = original_links(inv)
        member = next(expected[p] for p, link in links.items() if link['role'] == 'completed_frame')
        member['space'] = member.pop('fact')
        return links, expected

    if missing == 'fact':
        monkeypatch.setattr(service, '_links', incomplete_links)
    else:
        monkeypatch.setattr(service, '_bounded', incomplete_rows)
    with pytest.raises(RetirementUnavailable) as refusal:
        prepare(activated)
    assert refusal.value.reason == 'removal_unverified'
    with engine.connect() as db:
        assert not db.scalar(text('SELECT 1 FROM timelapse_retirements'))
    assert len(list(root.glob('frames_*/*.jpg'))) == 3


def test_term_deletion(activated, prepared_source, monkeypatch):
    from tests.test_contracts.test_term_retention_media import test_real_media_retirement_and_idempotent_receipt
    copy_tree(activated[2])
    confirm(activated)
    with activated[1].begin() as db:
        db.execute(text('UPDATE users SET group_id=1 WHERE id=3'))
    test_real_media_retirement_and_idempotent_receipt(prepared_source, monkeypatch)


@pytest.mark.parametrize('kind', ['trim', 'speed'])
def test_edited_video(activated, edit, kind):
    _, engine, root, tid, *_ = activated
    recipe = make_recipe('speed', multiplier=2) if kind == 'speed' else make_recipe('trim', start_seconds=0, end_seconds=.09)
    result = run(edit, recipe=recipe)
    if kind == 'speed':
        assert remove(activated).status_code == 204
    copy_tree(root)
    confirm(activated)
    response = remove(activated, result['result_tid'], result['result_nonce'])
    assert response.status_code == 204, response.text
    assert not list(root.glob('*.mp4'))
    from core.schema import bootstrap_database
    assert bootstrap_database(engine)['applied'] == []


@pytest.mark.parametrize('fault', ['byte', 'extra', 'symlink', 'swapped', 'wrong_root', 'moved', 'locks',
                                   'owner', 'mode', 'hard_link', 'file_symlink', 'revoked'])
def test_refuse_changed_copy(activated, monkeypatch, fault):
    _, engine, root, tid, nonce, _ = activated
    copy_tree(root)
    confirm(activated)
    video = next(root.glob('encode_*.mp4'))
    folder = next(root.glob('frames_*'))
    other = root.with_name('saved')
    if fault == 'byte':
        video.write_bytes(bytes([video.read_bytes()[0] ^ 1]) + video.read_bytes()[1:])
    elif fault == 'extra':
        (folder / 'unknown').write_bytes(b'extra')
    elif fault == 'symlink':
        folder.rename(other)
        folder.symlink_to(other, target_is_directory=True)
    elif fault == 'swapped':
        prepare(activated)
        folder.rename(other)
        shutil.copytree(other, folder)
    elif fault == 'wrong_root':
        with engine.begin() as db:
            db.execute(confirmations.update().values(root_device=confirmations.c.root_device + 1))
    elif fault == 'moved':
        root.rename(other)
        shutil.copytree(other, root)
    elif fault == 'locks':
        (root / '.locks').rename(other)
    elif fault == 'owner':
        other_owner(monkeypatch, video)
    elif fault == 'mode':
        video.chmod(0o666)
    elif fault == 'hard_link':
        os.link(video, other)
    elif fault == 'file_symlink':
        video.rename(other)
        video.symlink_to(other)
    elif fault == 'revoked':
        from modules.archives import timelapse_lifetime_action as service
        verify = service.verify_action

        def revoke(*args, **kwargs):
            token = verify(*args, **kwargs)
            with engine.begin() as db:
                db.execute(confirmations.update().values(locks_inode=1))
            return token

        monkeypatch.setattr(service, 'verify_action', revoke)
    before = video.read_bytes()
    result = remove(activated)
    assert result.status_code == 503, result.text
    assert video.read_bytes() == before and len(list(folder.glob('*.jpg'))) == 3
    assert not list(root.glob('.retirement/*'))
    if fault == 'byte':
        assert remove(activated).status_code == 503


def test_stale_preview_and_wrong_role(activated):
    client, engine, root, *_ = activated
    copy_tree(root)
    body = offer(activated)
    with engine.begin() as db:
        db.execute(text('UPDATE users SET group_id=1 WHERE id=3'))
    for path, data in [(CONFIRM, body), ('/timelapses/recheck-facts', {'all_ready': True})]:
        response = client.post(path, headers=headers(activated), json=data)
        assert response.status_code == 403
        assert response.json() == {'detail': 'Superadmin access required'}
    with engine.begin() as db:
        db.execute(text('UPDATE users SET group_id=NULL WHERE id=3'))
    (root / '.locks').rename(root / 'old-locks')
    assert client.post(CONFIRM, headers=headers(activated), json=body).status_code == 409
    with engine.connect() as db:
        assert not db.execute(select(confirmations)).first()


def test_platform_access_rechecked_after_route_admission(activated, monkeypatch):
    from modules.archives import timelapse_facts_recheck as service
    client, engine, root, *_ = activated
    copy_tree(root)
    body = offer(activated)
    original = service.fresh_action_principal

    def scoped(db, evidence):
        return dict(original(db, evidence), group_id=1)

    monkeypatch.setattr(service, 'fresh_action_principal', scoped)
    for path, data in [(CONFIRM, body), ('/timelapses/recheck-facts', {'all_ready': True})]:
        response = client.post(path, headers=headers(activated), json=data)
        assert response.status_code == 403
        assert response.json() == {'detail': 'Superadmin access required'}
    with engine.connect() as db:
        assert not db.execute(select(confirmations)).first()


def test_folder_offer_logs_only_unexpected_error_type(activated, monkeypatch, caplog):
    from modules.archives import timelapse_removal
    client, _, root, *_ = activated
    copy_tree(root)
    offer(activated)

    def broken(*args):
        raise RuntimeError('private storage detail')

    monkeypatch.setattr(timelapse_removal, 'folder_offers', broken)
    response = client.post('/timelapses/recheck-facts', headers=headers(activated), json={'all_ready': True})
    assert response.status_code == 200 and response.json()['results'][0]['reason'] == 'root_changed'
    assert 'RuntimeError' in caplog.text
    assert 'private storage detail' not in caplog.text + response.text


def test_confirmation_insert_conflict_rolls_back(activated, monkeypatch):
    from modules.archives import timelapse_removal as service
    client, engine, root, *_ = activated
    copy_tree(root)
    body = offer(activated)
    assert client.post(CONFIRM, headers=headers(activated), json=body).status_code == 200
    # Reproduce a stale reader at the unique insert, past the normal guard and pre-check.
    monkeypatch.setattr(service, '_active', lambda db, life: None)
    conflict = client.post(CONFIRM, headers=headers(activated), json=body)
    assert conflict.status_code == 409 and 'Reload' in conflict.json()['detail']
    with engine.connect() as db:
        assert len(db.execute(select(confirmations)).all()) == 1
        assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='timelapse.folder_confirmed'")) == 1


def test_duplicate_active_rows_never_authorize_removal(activated):
    from importlib import import_module
    client, engine, root, *_ = activated
    copy_tree(root)
    body = offer(activated)
    assert client.post(CONFIRM, headers=headers(activated), json=body).status_code == 200
    with engine.begin() as db:
        import_module('core.schema.migrations.104_timelapse_removal').active_root.drop(db)
        row = db.execute(select(confirmations)).mappings().one()
        db.execute(confirmations.insert().values(**dict(row, id='b'*32)))
    assert client.post(CONFIRM, headers=headers(activated), json=body).status_code == 409
    assert remove(activated).status_code == 503
    assert next(root.glob('encode_*.mp4')).exists()


def test_unconfirmed_seal_without_scope_uses_original_refusal(activated, prepared_source):
    from core.timelapse_manifest import _root
    from modules.archives.timelapse_lifetime_action import _load
    engine, root, tid, principal, nonce = prepared_source
    prepare(activated)
    copy_tree(root)
    with Session(engine) as db, _root(root) as (_, identity), pytest.raises(RetirementUnavailable) as refusal:
        _load(db, tid, principal, nonce, identity)
    assert refusal.value.reason == 'ownership_changed'  # 009b27f9


def test_no_scope_accepts_only_the_original_with_a_stale_confirmation(activated):
    from core.timelapse_manifest import _root
    from core.timelapse_publication_schema import lifetimes
    from modules.archives.timelapse_removal import confirmation
    _, engine, root, *_ = activated
    copy_tree(root)
    confirm(activated)
    with Session(engine) as db, _root(root) as (_, identity):
        life = db.execute(select(lifetimes)).mappings().one()
        with pytest.raises(RetirementUnavailable):
            confirmation(db, life, None, exact_root=identity)
    remount_original(root)
    with Session(engine) as db, _root(root) as (_, identity):
        assert confirmation(db, life, None, exact_root=identity) is None
        db.execute(confirmations.update().values(live_inode=identity.inode, locks_inode=(root / '.locks').stat().st_ino))
        with pytest.raises(RetirementUnavailable):
            confirmation(db, life, None, exact_root=identity)


@pytest.mark.parametrize('second', [False, True])
def test_prior_seal_never_adopted(activated, edit, second, monkeypatch):
    from modules.archives import timelapse_removal
    _, engine, root, *_ = activated
    speed = run(edit, recipe=make_recipe('speed', multiplier=2))
    if second:
        copy_tree(root)
        confirm(activated)
    prepare(activated)
    old = root.with_name('before-restore')
    root.rename(old)
    shutil.copytree(old, root)
    if second:
        assert 'folder changed after deletion started' in remove(activated).json()['detail']
    confirm(activated)  # another ready recording shares this stored root
    refused = remove(activated)
    assert refused.status_code == 503
    assert 'folder changed after deletion started' in refused.json()['detail']
    assert len(list(root.glob('*.mp4'))) == 2
    with engine.connect() as db:
        rows = db.execute(select(confirmations)).all()
        assert len(rows) == 1 + int(second)
        assert sum(r.superseded_at is None for r in rows) == 1
        assert all(r.pending == '{}' for r in rows)
    # The speed copy needs just its video, private directory and absent output.
    monkeypatch.setattr(timelapse_removal, 'MAX_OBJECTS', 3)
    assert remove(activated, speed['result_tid'], speed['result_nonce']).status_code == 204


@pytest.mark.parametrize('boundary', ['in_flight', 'rename_pending', 'rename', 'staged', 'unlink_pending',
                                      'unlink', 'unlink_confirmed', 'fsync_confirmed', 'retired', 'complete'])
def test_crash_then_resume(activated, monkeypatch, boundary):
    from modules.archives import timelapse_lifetime_action as action
    _, engine, root, tid, nonce, _ = activated
    copy_tree(root, mtime=True)
    confirm(activated)
    prepare(activated)
    handoff = action._take_handoff
    apply = action.apply_verified_action
    complete = action._complete

    class Crash(Exception):
        pass

    def step(*args):
        plan = handoff(*args)
        if (boundary == 'in_flight' or
                any(m['phase'] == boundary for m in plan['moves'] + plan['unlinks'])):
            raise Crash
        return plan

    def syscall(token, **kwargs):
        result = apply(token, **kwargs)
        if token.action == boundary:
            raise Crash
        return result

    def finish(*args):
        complete(*args)
        if boundary == 'complete':
            raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(action, '_take_handoff', step)
        patch.setattr(action, 'apply_verified_action', syscall)
        patch.setattr(action, '_complete', finish)
        with pytest.raises(Crash):
            action.retire_sealed_lifetime(engine, root, tid, credential(engine), expected_nonce=nonce)
    response = remove(activated)
    assert response.status_code == 204, response.text
    assert not list(root.glob('*.mp4')) and not list(root.glob('.retirement/*'))
    with engine.connect() as db:
        assert db.execute(text('SELECT state FROM timelapse_retirements')).scalar_one() == 'complete'


def test_confirmation_does_not_enable_edits(activated):
    client, _, root, tid, nonce, _ = activated
    copy_tree(root)
    confirm(activated)
    response = client.post(f'/timelapses/{tid}/speed', headers={**headers(activated), 'If-Match': f'"{nonce}"'},
                           json={'operation_id': 'a'*32, 'multiplier': 2})
    assert response.status_code == 503


def test_retention_reports_once_and_resumes_after_confirmation(activated):
    from sqlalchemy.orm import Session
    from modules.archives.timelapse_removal import removal_notices
    _, engine, root, tid, *_ = activated
    copy_tree(root)
    mark(engine, tid)
    assert purge_due(engine, root) == purge_due(engine, root) == 0
    with Session(engine) as db:
        assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='controlled_part.purge_refused'")) == 1
        notice, = removal_notices(db)
        assert notice['kind'] == 'folder_changed' and notice['count'] == 1
    confirm(activated)
    assert purge_due(engine, root) == 1
    with Session(engine) as db:
        assert not removal_notices(db)


def test_retention_reports_interrupted_once(activated):
    from sqlalchemy.orm import Session
    from modules.archives.timelapse_removal import removal_notices
    _, engine, root, tid, *_ = activated
    prepare(activated)
    copy_tree(root)
    mark(engine, tid)
    assert purge_due(engine, root) == purge_due(engine, root) == 0
    with Session(engine) as db:
        assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='controlled_part.purge_refused'")) == 1
        assert removal_notices(db)[0]['kind'] == 'removal_interrupted'
    assert list(root.glob('encode_*.mp4'))


@pytest.mark.parametrize('original', [False, True])
def test_returned_folder_clears_only_moved_notice_before_retry(activated, original):
    from core.timelapse_publication_recovery import leftovers
    from modules.archives.controlled_retention import _waiting_for_folder
    from modules.archives.timelapse_recovery import leftover, record
    _, engine, root, tid, nonce, _ = activated
    copy_tree(root)
    confirm(activated)
    if original:
        remount_original(root)
    video = next(root.glob('encode_*.mp4'))
    frame = next(root.glob('frames_*/*.jpg'))
    with Session(engine) as db:
        record(db, 'attention', [leftover(video.name, None, 'folder_changed'),
                                 leftover(str(frame.relative_to(root)), frame.stat().st_size, 'object_changed')], tid, nonce)
        saved = db.execute(select(leftovers).where(leftovers.c.version_nonce == nonce)).mappings().all()
        notices = [r for r in saved if r['reason'] == 'folder_changed']
        other = [r for r in saved if r['reason'] == 'object_changed']
        assert _waiting_for_folder(db, root, tid, nonce, notices, other) is original
        assert db.scalars(select(leftovers.c.reason).where(leftovers.c.version_nonce == nonce)).all() == ['object_changed']


def test_confirmed_edited_file_not_released(activated):
    client, engine, root, tid, nonce, _ = activated
    copy_tree(root)
    confirm(activated)
    video = next(root.glob('encode_*.mp4'))
    video.write_bytes(bytes(len(video.read_bytes())))
    response = client.delete(f'/timelapses/{tid}?release=true',
                             headers={**headers(activated), 'If-Match': f'"{nonce}"'})
    assert response.status_code == 503, response.text
    with engine.connect() as db:
        assert not db.execute(text('SELECT 1 FROM timelapse_retirements')).first()
    assert video.exists()


class TestFrameCleanup:
    @pytest.fixture
    def prepared_source(self, frame_writer, review_db, monkeypatch, request):
        from tests.test_contracts import test_timelapse_frame_cleanup as frames
        value = frames.encoder.__wrapped__(frame_writer, review_db, monkeypatch)
        if request.param == 'complete':
            return frames.prepared_source.__wrapped__(value, review_db)
        frames.interrupt(value, review_db, monkeypatch, 'intent')
        return frames.ready(value, review_db)

    @pytest.mark.parametrize('prepared_source', ['interrupted'], indirect=True)
    def test_same_root_inode_frame_recovery(self, activated, monkeypatch):
        from sqlalchemy.orm import sessionmaker
        from modules.archives.timelapse_frame_cleanup import recover_removals
        _, engine, root, *_ = activated
        restore_disk(root, monkeypatch)
        sessions = sessionmaker(bind=engine)
        frames = sorted(root.glob('frames_*/*.jpg'))
        recover_removals(sessions, root)
        assert len(frames) == 3 and all(p.exists() for p in frames)
        confirm(activated)
        with engine.begin() as db:
            row = db.execute(select(confirmations)).one()
            db.execute(confirmations.update().values(locks_inode=row.locks_inode + 1))
        recover_removals(sessions, root)
        assert all(p.exists() for p in frames)
        with engine.begin() as db:
            assert db.scalar(select(confirmations.c.pending)) == '{}'
            db.execute(confirmations.update().values(locks_inode=row.locks_inode))
        recover_removals(sessions, root)
        assert not frames[0].parent.exists()
        with sessions() as db:
            assert db.scalar(text('SELECT phase FROM timelapse_frame_namespaces')) == 'retired'

    @pytest.mark.parametrize('prepared_source', ['interrupted'], indirect=True)
    @pytest.mark.parametrize('when', ['opened', 'persisted', 'before_unlink'])
    def test_frame_folder_swapped_after_open(self, activated, monkeypatch, when):
        from sqlalchemy.orm import sessionmaker
        from modules.archives import timelapse_frame_cleanup as cleanup
        _, engine, root, *_ = activated
        copy_tree(root)
        confirm(activated)
        folder = next(root.glob('frames_*'))
        held = root.with_name('held')
        finish, bind, remove_files = cleanup._finish_copy, cleanup.bind_plan, cleanup._remove_files
        plans = []

        def swap():
            folder.rename(held)
            shutil.copytree(held, folder)

        def after_open(*args):
            if when == 'opened':
                swap()
            return finish(*args)

        def persist(db, row, nonce, plan=None):
            bind(db, row, nonce, plan)
            if plan:
                plans.append(plan)
                if when == 'persisted':
                    swap()

        def before_unlink(journal, *args):
            with engine.connect() as db:
                pending = json.loads(db.scalar(select(confirmations.c.pending)))
            assert pending['frames:' + journal.nonce][folder.name][0] == folder.stat().st_ino
            swap()
            return remove_files(journal, *args)

        if when == 'before_unlink':
            monkeypatch.setattr(cleanup, '_remove_files', before_unlink)
        monkeypatch.setattr(cleanup, '_finish_copy', after_open)
        monkeypatch.setattr(cleanup, 'bind_plan', persist)
        cleanup.recover_removals(sessionmaker(bind=engine), root)
        assert len(plans) == int(when != 'opened')
        assert len(list(folder.glob('*.jpg'))) == len(list(held.glob('*.jpg'))) == 3
        with engine.connect() as db:
            assert db.scalar(text('SELECT phase FROM timelapse_frame_namespaces')) == 'retiring'

    @pytest.mark.parametrize('prepared_source', ['interrupted'], indirect=True)
    def test_pin_release_failure_preserves_frame_refusal(self, activated, monkeypatch, caplog):
        from sqlalchemy.orm import sessionmaker
        from modules.archives import timelapse_frame_cleanup as cleanup
        _, engine, root, *_ = activated
        copy_tree(root)
        confirm(activated)
        bind = cleanup.bind_plan

        def refuse(*args):
            raise cleanup.EncodeUnavailable('frame_mismatch')

        def broken(db, row, nonce, plan=None):
            bind(db, row, nonce, plan)
            if not plan:
                raise RuntimeError('private storage detail')

        monkeypatch.setattr(cleanup, '_remove_files', refuse)
        monkeypatch.setattr(cleanup, 'bind_plan', broken)
        cleanup.recover_removals(sessionmaker(bind=engine), root)
        with engine.connect() as db:
            assert db.scalar(text('SELECT retiring_reason FROM timelapse_frame_namespaces')) == 'frame_mismatch'
            assert db.scalar(select(confirmations.c.pending)) != '{}'
        assert 'RuntimeError' in caplog.text and 'private storage detail' not in caplog.text

    @pytest.mark.parametrize('prepared_source', ['interrupted'], indirect=True)
    @pytest.mark.parametrize('refused', [False, True])
    def test_only_completed_original_frame_cleanup_clears_copy_plan(self, activated, monkeypatch, refused):
        from sqlalchemy.orm import sessionmaker
        from modules.archives import timelapse_frame_cleanup as cleanup
        from tests.test_contracts.test_timelapse_frame_cleanup import Crash
        _, engine, root, *_ = activated
        copy_tree(root)
        confirm(activated)
        sessions = sessionmaker(bind=engine)

        def interrupt(*args):
            raise Crash

        with monkeypatch.context() as patch:
            patch.setattr(cleanup, '_remove_files', interrupt)
            with pytest.raises(Crash):
                cleanup.recover_removals(sessions, root)
        with sessions() as db:
            pending = db.scalar(select(confirmations.c.pending))
            assert pending != '{}'
        remount_original(root)
        if refused:
            next(root.glob('frames_*/*.jpg')).write_bytes(b'changed')
        cleanup.recover_removals(sessions, root)
        with sessions() as db:
            assert db.scalar(text('SELECT phase FROM timelapse_frame_namespaces')) == ('retiring' if refused else 'retired')
            assert db.scalar(select(confirmations.c.pending)) == (pending if refused else '{}')

    @pytest.mark.parametrize('prepared_source', ['complete'], indirect=True)
    def test_delete_after_frame_cleanup(self, activated, prepared_source):
        copy_tree(activated[2])
        confirm(activated)
        response = remove(activated)
        assert response.status_code == 204, response.text
        assert not list(activated[2].glob('*.mp4'))

    @pytest.mark.parametrize('prepared_source', ['interrupted'], indirect=True)
    @pytest.mark.parametrize('case', ['original', 'confirmed', 'unconfirmed', 'changed', 'extra', 'missing', 'video', 'moved',
                                      'revoked', 'swapped'])
    def test_frame_cleanup_after_move(self, activated, prepared_source, case, monkeypatch):
        from sqlalchemy.orm import sessionmaker
        from modules.archives import timelapse_frame_cleanup as cleanup
        _, engine, root, *_ = activated
        if case != 'original':
            copy_tree(root, mtime=True)
        if case not in ('original', 'unconfirmed'):
            confirm(activated)
        frames = sorted(root.glob('frames_*/*.jpg'))
        video = next(root.glob('encode_*.mp4'))
        if case in ('changed', 'video'):
            target = frames[-1] if case == 'changed' else video
            data = target.read_bytes()
            target.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        elif case == 'extra':
            (frames[0].parent / 'extra.jpg').write_bytes(b'unowned')
        elif case == 'missing':
            frames.pop().unlink()
        elif case == 'moved':
            old = root.with_name('moved-again')
            root.rename(old)
            shutil.copytree(old, root)
        after_hash = []
        if case in ('revoked', 'swapped'):
            verify = cleanup.verify_remaining

            def change(*args, **kwargs):
                remaining = verify(*args, **kwargs)
                if case == 'revoked':
                    with engine.begin() as db:
                        db.execute(confirmations.update().values(locks_inode=1))
                else:
                    held = root / 'held'
                    frames[-1].rename(held)
                    shutil.copy2(held, frames[-1])
                after_hash.append(True)
                return remaining

            monkeypatch.setattr(cleanup, 'verify_remaining', change)
        before = {p: p.read_bytes() for p in root.glob('frames_*/*')}
        saved_video = video.read_bytes()
        cleanup.recover_removals(sessionmaker(bind=engine), root)
        if case in ('revoked', 'swapped'):
            assert after_hash
        assert video.read_bytes() == saved_video
        with engine.connect() as db:
            phase = db.scalar(text('SELECT phase FROM timelapse_frame_namespaces'))
        if case in ('original', 'confirmed'):
            assert phase == 'retired' and not list(root.glob('frames_*'))
            assert remove(activated).status_code == 204
        else:
            assert phase == 'retiring'
            assert remove(activated).status_code == 503
            assert {p: p.read_bytes() for p in root.glob('frames_*/*')} == before


    @pytest.mark.parametrize('prepared_source', ['interrupted'], indirect=True)
    @pytest.mark.parametrize('boundary', ['first', 'last', 'directory', 'changed', 'before', 'third_folder'])
    def test_copy_cleanup_restart(self, activated, boundary, monkeypatch):
        from sqlalchemy.orm import sessionmaker
        from modules.archives import timelapse_frame_cleanup as cleanup
        from tests.test_contracts.test_timelapse_frame_cleanup import Crash
        _, engine, root, *_ = activated
        copy_tree(root)
        confirm(activated)
        frames = sorted(root.glob('frames_*/*.jpg'))
        sessions = sessionmaker(bind=engine)
        syscall = 'rmdir' if boundary == 'directory' else 'unlink'
        original = getattr(os, syscall)
        calls = []

        def interrupt(name, **kwargs):
            if not calls:
                with engine.begin() as db:
                    pending = json.loads(db.scalar(select(confirmations.c.pending)))
                    plan, = pending.values()
                    assert {str(p.relative_to(root)) for p in [*frames, frames[0].parent]} <= plan.keys()
                    db.execute(confirmations.update().values(pending=confirmations.c.pending))
            if boundary == 'before':
                raise OSError
            original(name, **kwargs)
            calls.append(name)
            if boundary != 'last' or len(calls) == len(frames):
                raise Crash

        with monkeypatch.context() as patch:
            patch.setattr(os, syscall, interrupt)
            if boundary == 'before':
                cleanup.recover_removals(sessions, root)
                with sessions() as db:
                    assert db.scalar(select(confirmations.c.pending)) == '{}'
                assert all(p.exists() for p in frames)
            else:
                with pytest.raises(Crash):
                    cleanup.recover_removals(sessions, root)
        if boundary == 'changed':
            frames[-1].write_bytes(b'changed after crash')
        if boundary == 'third_folder':
            with sessions() as db:
                saved = db.execute(select(confirmations)).one()
                lifetime = db.scalar(text('SELECT lifetime_nonce FROM timelapse_frame_namespaces'))
                assert set(json.loads(saved.pending)) == {'frames:' + lifetime}
            assert len(list(root.glob('frames_*/*.jpg'))) == 2
            with third_folder(root, monkeypatch):
                cleanup.recover_removals(sessions, root)
                with sessions() as db:
                    assert db.scalar(text('SELECT phase FROM timelapse_frame_namespaces')) == 'retiring'
                    assert db.execute(select(confirmations)).one() == saved
                assert remove(activated).status_code == 409
                assert len(list(root.glob('frames_*/*.jpg'))) == 3
                with sessions() as db:
                    assert db.execute(select(confirmations)).one() == saved
        cleanup.recover_removals(sessions, root)
        with sessions() as db:
            phase = db.scalar(text('SELECT phase FROM timelapse_frame_namespaces'))
            if boundary == 'changed':
                assert phase == 'retiring' and all(p.exists() for p in frames[1:])
            else:
                assert phase == 'retired' and not frames[0].parent.exists()
                assert db.scalar(select(confirmations.c.pending)) == '{}'

    @pytest.mark.parametrize('prepared_source', ['interrupted'], indirect=True)
    @pytest.mark.parametrize('role', ['source', 'output'])
    def test_cleanup_requires_digest(self, activated, role, monkeypatch):
        from sqlalchemy.orm import sessionmaker
        from modules.archives.timelapse_encode import EncodeJournal
        from modules.archives.timelapse_frame_cleanup import recover_removals
        _, engine, root, *_ = activated
        copy_tree(root)
        confirm(activated)
        load = EncodeJournal.load

        def incomplete(*args):
            row, saved = load(*args)
            next(f for f in saved if f['role'] == role)['digest_sha256'] = None
            return row, saved

        monkeypatch.setattr(EncodeJournal, 'load', incomplete)
        recover_removals(sessionmaker(bind=engine), root)
        with engine.connect() as db:
            assert db.scalar(text('SELECT retiring_reason FROM timelapse_frame_namespaces')) == 'removal_unverified'
        assert len(list(root.glob('frames_*/*.jpg'))) == 3

    @pytest.mark.parametrize('prepared_source', ['interrupted'], indirect=True)
    @pytest.mark.parametrize('remount', [False, True])
    def test_original_cleanup_needs_no_graph_fence(self, activated, remount, monkeypatch):
        from sqlalchemy.orm import sessionmaker
        from modules.archives import timelapse_snapshot_graph
        from modules.archives.timelapse_frame_cleanup import recover_removals
        _, engine, root, *_ = activated
        if remount:
            copy_tree(root)
            confirm(activated)
            remount_original(root)
        monkeypatch.setattr(timelapse_snapshot_graph, 'fence_graph_scope', lambda *a, **kw: pytest.fail('new fence'))
        recover_removals(sessionmaker(bind=engine), root)
        with engine.connect() as db:
            assert db.scalar(text('SELECT phase FROM timelapse_frame_namespaces')) == 'retired'


def test_acknowledgement_never_allows_frame_append(activated, frame_writer, review_db):
    writer, _, root, _ = frame_writer
    review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,print_file_id,charged_to_org_id,status) "
                           "VALUES(445,'Next print',77,111,1,'printing')"))
    review_db.commit()
    ticket = writer.get_or_create_timelapse(review_db, 77, 445, return_ticket=True)
    assert writer.capture_frame(77, ticket.timelapse_id, nonce=ticket.nonce, job_id=445)
    copy_tree(root)
    confirm(activated)
    before = set(root.glob('frames_*/*.jpg'))
    assert not writer.capture_frame(77, ticket.timelapse_id, nonce=ticket.nonce, job_id=445)
    assert set(root.glob('frames_*/*.jpg')) == before


def test_verified_ctime_is_exact_after_rename(activated, monkeypatch):
    from core.timelapse_staging_fs import StagingFilesystemUnavailable
    from modules.archives import timelapse_lifetime_action as action
    _, engine, root, tid, nonce, _ = activated
    copy_tree(root)
    confirm(activated)
    prepare(activated)
    handoff = action._take_handoff
    modified = []

    def change(*args):
        plan = handoff(*args)
        if plan['unlinks'] and not modified:
            file = next(r for r in plan['objects'] if r['relative_path'].endswith('.mp4'))
            path = root / '.retirement' / file['quarantine_name']
            info = path.stat()
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
            assert path.stat().st_ctime_ns != info.st_ctime_ns
            modified.append(path)
        return plan

    monkeypatch.setattr(action, '_take_handoff', change)
    with pytest.raises(StagingFilesystemUnavailable):
        action.retire_sealed_lifetime(engine, root, tid, credential(engine), expected_nonce=nonce)
    assert modified and modified[0].is_file()


def test_audit_failure_does_not_confirm(activated, monkeypatch):
    from modules.archives import timelapse_removal as service
    client, engine, root, *_ = activated
    copy_tree(root)
    body = offer(activated)

    def fail(*args):
        raise OSError

    monkeypatch.setattr(service, 'log_audit', fail)
    assert client.post(CONFIRM, headers=headers(activated), json=body).status_code == 409
    with engine.connect() as db:
        assert not db.execute(select(confirmations)).first()
    assert remove(activated).status_code == 503


def test_no_acknowledgement_needed_for_unchanged_storage(activated):
    assert remove(activated).status_code == 204
    with activated[1].connect() as db:
        assert not db.execute(select(confirmations)).first()


@pytest.mark.parametrize('same_storage', [True, False])
def test_only_shared_storage_fences_an_inode(activated, frame_writer, review_db, same_storage):
    from core.timelapse_manifest import _root
    from core.timelapse_media_lock import acquire_media_guard
    from core.timelapse_publication_schema import facts, publications
    from modules.archives.timelapse_lifetime_action import _foreign_collisions
    from modules.archives.timelapse_snapshot_graph import fence_graph_scope
    writer, _, root, _ = frame_writer
    if not same_storage:
        copy_tree(root)
    review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,print_file_id,charged_to_org_id,status) "
                           "VALUES(445,'Next print',77,111,1,'printing')"))
    review_db.commit()
    ticket = writer.get_or_create_timelapse(review_db, 77, 445, return_ticket=True)
    assert writer.capture_frame(77, ticket.timelapse_id, nonce=ticket.nonce, job_id=445)
    with acquire_media_guard(root, ticket.timelapse_id) as guard, _root(root) as (_, identity):
        scope = fence_graph_scope(review_db, guard, identity, retirement_proofs=True)
        old = review_db.execute(select(publications).where(publications.c.kind == 'encode')).mappings().one()
        output = review_db.execute(select(facts).where(facts.c.operation_id == old['operation_id'],
                                  facts.c.role == 'output')).mappings().one()
        exact = {(identity.device, output['inode'])}
        renumbered = {(identity.device + 1, output['inode'])}
        args = ticket.nonce, [old], [output]
        # 009b27f9 accepted exact collision evidence without a scope, never a projected match.
        assert _foreign_collisions(review_db, exact, *args, None) == [output]
        assert _foreign_collisions(review_db, exact, *args, object()) == [output]
        with pytest.raises(RetirementUnavailable) as refused:
            _foreign_collisions(review_db, renumbered, *args, None)
        assert refused.value.reason == 'shared_workspace'
        if not same_storage:
            with pytest.raises(RetirementUnavailable) as refused:
                _foreign_collisions(review_db, renumbered, *args, scope)
            assert refused.value.reason == 'shared_workspace'
        assert _foreign_collisions(review_db, exact, *args, scope) == [output]
        review_db.rollback()
    if not same_storage:
        confirm(activated)
        with acquire_media_guard(root, ticket.timelapse_id) as guard, _root(root) as (_, identity):
            scope = fence_graph_scope(review_db, guard, identity, retirement_proofs=True)
            assert _foreign_collisions(review_db, exact, *args, scope) == []
            review_db.rollback()


def test_retention_reports_bad_content_once(activated):
    from sqlalchemy.orm import Session
    from modules.archives.timelapse_removal import removal_notices
    _, engine, root, tid, *_ = activated
    copy_tree(root)
    confirm(activated)
    mark(engine, tid)
    video = next(root.glob('encode_*.mp4'))
    video.write_bytes(bytes(len(video.read_bytes())))
    assert purge_due(engine, root) == purge_due(engine, root) == 0
    with Session(engine) as db:
        assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='controlled_part.purge_refused'")) == 1
        assert removal_notices(db)[0]['kind'] == 'removal_unverified'
    assert video.exists()


def test_one_confirmation_covers_two_lifetimes(activated, edit):
    _, engine, root, *_ = activated
    speed = run(edit, recipe=make_recipe('speed', multiplier=2))
    copy_tree(root)
    confirm(activated)
    assert remove(activated).status_code == 204
    assert remove(activated, speed['result_tid'], speed['result_nonce']).status_code == 204
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM audit_logs WHERE action='timelapse.folder_confirmed'")).scalar_one() == 1
        assert db.execute(text("SELECT count(*) FROM timelapse_retirements WHERE state='complete'")).scalar_one() == 2


def test_new_folder_offer_does_not_repair_the_original_facts(activated):
    client, engine, root, tid, *_ = activated
    copy_tree(root)
    confirm(activated)
    with engine.connect() as db:
        before = db.execute(text('SELECT * FROM timelapse_publication_facts ORDER BY operation_id,role,relative_path')).all()
    response = client.post('/timelapses/recheck-facts', json={'timelapse_ids': [tid]}, headers=headers(activated))
    assert response.json() == {'results': [{'timelapse_id': tid, 'status': 'refused', 'reason': 'root_changed'}],
                               'next_after_id': None}
    with engine.connect() as db:
        assert before == db.execute(text('SELECT * FROM timelapse_publication_facts ORDER BY operation_id,role,relative_path')).all()
        assert not db.execute(text("SELECT 1 FROM audit_logs WHERE action='timelapse.facts_reverified'")).first()


def test_api_token_cannot_confirm_for_an_administrator(activated):
    import secrets
    from core.auth import hash_password

    client, engine, root, *_ = activated
    copy_tree(root)
    body = offer(activated)
    assert client.post(CONFIRM, json=body).status_code == 401
    key = 'odin_' + secrets.token_hex(24)
    with engine.begin() as db:
        db.execute(text("INSERT INTO api_tokens(name,user_id,token_prefix,token_hash,scopes) "
                        "VALUES('test',3,:prefix,:hash,:scopes)"),
                   {'prefix': key[:10], 'hash': hash_password(key), 'scopes': '["read:printers"]'})
    assert client.post(CONFIRM, json=body, headers={'X-API-Key': key}).status_code == 403
    with engine.connect() as db:
        assert not db.execute(select(confirmations)).first()


def remount_original(root):
    root.rename(root.with_name('copy'))
    root.with_name(root.name + '-original').rename(root)


@pytest.mark.parametrize('result', ['complete', 'refused', 'staging', 'cleanup_error'])
def test_only_original_completion_clears_its_copy_keys(activated, result, monkeypatch):
    from core.timelapse_staging_fs import StagingFilesystemUnavailable
    from modules.archives import timelapse_lifetime_action as action
    _, engine, root, tid, nonce, _ = activated
    copy_tree(root)
    confirm(activated)
    prepare(activated)
    other = {'other': {'a': [1, 2, 3]}}
    with engine.begin() as db:
        pending = json.loads(db.scalar(select(confirmations.c.pending)))
        pending.update(other)
        pending['frames:' + nonce] = pending[nonce]
        if result == 'refused':
            del pending[nonce]
            pending['retry:' + nonce] = 'proof'
        raw = 'invalid' if result == 'cleanup_error' else json.dumps(pending)
        db.execute(confirmations.update().values(pending=raw))
    remount_original(root)
    if result == 'refused':
        next(root.glob('encode_*.mp4')).chmod(0o666)
        assert remove(activated).status_code == 409
    elif result == 'staging':
        def mismatch(*args, **kwargs):
            raise StagingFilesystemUnavailable('object_changed')

        monkeypatch.setattr(action, 'verify_action', mismatch)
        with pytest.raises(StagingFilesystemUnavailable):
            action.retire_sealed_lifetime(engine, root, tid, credential(engine), expected_nonce=nonce)
    else:
        assert remove(activated).status_code == 204
    with engine.connect() as db:
        saved = db.scalar(select(confirmations.c.pending))
        if result == 'complete':
            assert json.loads(saved) == other
        else:
            assert saved == raw


def test_retry_survives_refusal_on_third_folder_with_original_inode(activated, monkeypatch):
    _, engine, root, _, nonce, _ = activated
    copy_tree(root)
    confirm(activated)
    prepare(activated)
    video = next(root.glob('encode_*.mp4'))
    mode = video.stat().st_mode
    video.chmod(0o666)
    assert remove(activated).status_code == 503
    with engine.connect() as db:
        saved = db.execute(select(confirmations)).one()
        assert set(json.loads(saved.pending)) == {'retry:' + nonce}
    with third_folder(root, monkeypatch):
        assert remove(activated).status_code == 409
        with engine.connect() as db:
            assert db.execute(select(confirmations)).one() == saved
    video.chmod(mode)
    assert remove(activated).status_code == 204
    assert not video.exists()


@pytest.mark.parametrize('retention', [True, False])
def test_remount_original_after_confirming_copy(activated, edit, retention, monkeypatch):
    from modules.archives import timelapse_lifetime_action as action
    from modules.archives.timelapse_removal import removal_notices
    from tests.test_contracts.test_timelapse_frame_cleanup import Crash
    _, engine, root, tid, nonce, _ = activated
    run(edit, recipe=make_recipe('speed', multiplier=2))
    prepare(activated)
    handoff = action._take_handoff

    def interrupt(*args):
        plan = handoff(*args)
        if any(m['phase'] == 'staged' for m in plan['moves']):
            raise Crash
        return plan

    with monkeypatch.context() as patch:
        patch.setattr(action, '_take_handoff', interrupt)
        with pytest.raises(Crash):
            action.retire_sealed_lifetime(engine, root, tid, credential(engine), expected_nonce=nonce)
    copy_tree(root)
    confirm(activated)
    if retention:
        mark(engine, tid)
        assert purge_due(engine, root) == 0
    remount_original(root)
    if retention:
        assert purge_due(engine, root) == 1
    else:
        assert remove(activated).status_code == 204
    with Session(engine) as db:
        assert not removal_notices(db)
        assert not db.scalar(text("SELECT 1 FROM timelapse_leftovers WHERE state='attention'"))
    assert not list(root.glob('encode_*.mp4'))


@pytest.mark.parametrize('fault', ['mode', 'owner', 'type', 'link'])
@pytest.mark.parametrize('path', ['retention', 'delete', 'staging'])
def test_retries_corrected_member(activated, monkeypatch, fault, path):
    from modules.archives import timelapse_media_provider
    from modules.archives.timelapse_removal import removal_notices
    _, engine, root, tid, nonce, _ = activated
    copy_tree(root)
    confirm(activated)
    if path == 'retention':
        mark(engine, tid)
    else:
        prepare(activated)
    video = next(root.glob('encode_*.mp4'))
    mode = video.stat().st_mode
    held = root.with_name('held')

    def damage():
        if fault == 'mode':
            video.chmod(0o666)
        elif fault == 'owner':
            other_owner(patch, video)
        elif fault == 'type':
            video.rename(held)
            video.symlink_to(held)
        else:
            os.link(video, held)

    with monkeypatch.context() as patch:
        if path == 'staging':
            provider = timelapse_media_provider.TimelapseMediaService
            retire = provider.retire_sealed_lifetime

            def change_after_preparation(*args, **kwargs):
                damage()
                return retire(*args, **kwargs)

            patch.setattr(provider, 'retire_sealed_lifetime', change_after_preparation)
        else:
            damage()
        if path == 'retention':
            assert purge_due(engine, root) == purge_due(engine, root) == 0
            with Session(engine) as db:
                assert removal_notices(db)[0]['kind'] == 'removal_unverified'
                assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='controlled_part.purge_refused'")) == 1
        else:
            response = remove(activated)
            assert response.status_code == 503 and 'Check their contents and permissions' in response.json()['detail']
            with engine.connect() as db:
                assert set(json.loads(db.scalar(select(confirmations.c.pending)))) == {'retry:' + nonce}
                assert db.scalar(text('SELECT reason_code FROM timelapse_retirements')) == 'object_changed'
            assert video.exists()
    if fault == 'mode':
        video.chmod(mode)
    elif fault == 'type':
        video.unlink()
        held.rename(video)
    elif fault == 'link':
        held.unlink()
    if path == 'retention':
        assert purge_due(engine, root) == 1
    else:
        assert remove(activated).status_code == 204
    with Session(engine) as db:
        assert not removal_notices(db)


@pytest.mark.parametrize('stage', ['prepared', 'staging'])
def test_refusal_releases_pins_then_retries_same_members(activated, edit, monkeypatch, stage):
    from modules.archives import timelapse_removal, timelapse_lifetime_action as action
    from core.timelapse_staging_fs import StagingFilesystemUnavailable
    _, engine, root, tid, nonce, _ = activated
    speed = run(edit, recipe=make_recipe('speed', multiplier=2))
    copy_tree(root)
    confirm(activated)
    prepare(activated)
    frame = sorted(root.glob('frames_*/*.jpg'))[-1]
    mode = frame.stat().st_mode
    frame.chmod(0o666)
    if stage == 'prepared':
        with pytest.raises(RetirementUnavailable) as error:
            prepare(activated)
    else:
        with pytest.raises((StagingFilesystemUnavailable, RetirementUnavailable)) as error:
            action.retire_sealed_lifetime(engine, root, tid, credential(engine), expected_nonce=nonce)
    assert error.value.reason == 'removal_unverified'
    with engine.connect() as db:
        assert nonce not in json.loads(db.scalar(select(confirmations.c.pending)))
        assert db.scalar(text('SELECT reason_code FROM timelapse_retirements')) == 'object_changed'
    with monkeypatch.context() as patch:
        patch.setattr(timelapse_removal, 'MAX_OBJECTS', 3)
        assert remove(activated, speed['result_tid'], speed['result_nonce']).status_code == 204
    frame.chmod(mode)
    response = remove(activated)
    assert response.status_code == 204, response.text
    with engine.connect() as db:
        assert db.scalar(select(confirmations.c.pending)) == '{}'


def test_other_plan_changes_during_verification(activated, edit, monkeypatch):
    from modules.archives import timelapse_lifetime_prepare as service
    _, engine, root, tid, nonce, _ = activated
    speed = run(edit, recipe=make_recipe('speed', multiplier=2))
    copy_tree(root)
    confirm(activated)
    # The root-wide file lock serializes actual prepares. Replay the other
    # recording's real pin write between the two database snapshots.
    prepare_request_lifetime_retirement(engine, root, speed['result_tid'], credential(engine),
        expected_nonce=speed['result_nonce'], budget=VerificationBudget())
    with engine.begin() as db:
        row = dict(db.execute(select(confirmations)).mappings().one())
        other = json.loads(row.pop('pending'))[speed['result_nonce']]
        db.execute(confirmations.update().values(pending='{}'))
    capture = service.capture_evidence

    def interleave(path, manifest, operation, deadline):
        result = capture(path, manifest, operation, deadline)
        if operation == nonce:
            with Session(engine) as db:
                service.bind_plan(db, row, speed['result_nonce'], other)
                db.commit()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(service, 'capture_evidence', interleave)
        prepare(activated)
    with engine.connect() as db:
        assert set(json.loads(db.scalar(select(confirmations.c.pending)))) == {nonce, speed['result_nonce']}
    assert remove(activated).status_code == 204
    assert remove(activated, speed['result_tid'], speed['result_nonce']).status_code == 204


def test_pending_compare_and_swap_merges_only_other_operations(activated, monkeypatch):
    from modules.archives.timelapse_removal import bind_plan
    _, engine, root, *_ = activated
    copy_tree(root)
    confirm(activated)
    with Session(engine) as db:
        row = dict(db.execute(select(confirmations)).mappings().one())
        row.pop('pending')
        read = db.scalar
        calls = []

        def concurrent_change(query):
            raw = read(query)
            if not calls:
                db.execute(confirmations.update().values(pending=json.dumps({'other': {'a': [1, 2, 3]}})))
            calls.append(raw)
            return raw

        monkeypatch.setattr(db, 'scalar', concurrent_change)
        bind_plan(db, row, 'current', {'b': [2, 3, 4]})
        assert len(calls) == 2
        assert set(json.loads(read(select(confirmations.c.pending)))) == {'current', 'other'}
        db.execute(confirmations.update().values(locks_inode=1))
        with pytest.raises(RetirementUnavailable):
            bind_plan(db, row, 'new', {'c': [3, 4, 5]})
