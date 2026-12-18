"""Deletion of restored recordings uses the sealed journal and exact live receipts."""
import os
import shutil

import pytest
from sqlalchemy import select, text

from core.timelapse_recipes import make_recipe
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
    assert case[0].post(CONFIRM, headers=headers(case), json=body).status_code == 409


def prepare(case):
    _, engine, root, tid, nonce, _ = case
    prepare_request_lifetime_retirement(engine, root, tid, credential(engine), expected_nonce=nonce,
                                        budget=VerificationBudget())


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
    assert client.post(CONFIRM, headers=headers(activated), json=body).status_code == 403
    with engine.begin() as db:
        db.execute(text('UPDATE users SET group_id=NULL WHERE id=3'))
    (root / '.locks').rename(root / 'old-locks')
    assert client.post(CONFIRM, headers=headers(activated), json=body).status_code == 409
    with engine.connect() as db:
        assert not db.execute(select(confirmations)).first()


@pytest.mark.parametrize('second', [False, True])
def test_prior_seal_never_adopted(activated, edit, second):
    _, engine, root, *_ = activated
    run(edit, recipe=make_recipe('speed', multiplier=2))
    if second:
        copy_tree(root)
        confirm(activated)
    prepare(activated)
    old = root.with_name('before-restore')
    root.rename(old)
    shutil.copytree(old, root)
    confirm(activated)  # another ready recording shares this stored root
    assert remove(activated).status_code == 503
    assert len(list(root.glob('*.mp4'))) == 2
    with engine.connect() as db:
        rows = db.execute(select(confirmations)).all()
        assert len(rows) == 1 + int(second)
        assert sum(r.superseded_at is None for r in rows) == 1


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

    @pytest.mark.parametrize('prepared_source', ['complete'], indirect=True)
    def test_delete_after_frame_cleanup(self, activated, prepared_source):
        copy_tree(activated[2])
        confirm(activated)
        response = remove(activated)
        assert response.status_code == 204, response.text
        assert not list(activated[2].glob('*.mp4'))

    @pytest.mark.parametrize('prepared_source', ['interrupted'], indirect=True)
    def test_interrupted_frame_cleanup_keeps_refusing(self, activated, prepared_source):
        from sqlalchemy.orm import sessionmaker
        from modules.archives.timelapse_frame_cleanup import recover_removals
        _, engine, root, *_ = activated
        copy_tree(root)
        confirm(activated)
        recover_removals(sessionmaker(bind=engine), root)
        assert remove(activated).status_code == 503
        assert len(list(root.glob('frames_*/*.jpg'))) == 3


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
        confirm(activated)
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
        conflicts = _foreign_collisions(review_db, {(identity.device, output['inode'])}, ticket.nonce,
                                        [old], [output], scope)
        assert conflicts == ([output] if same_storage else [])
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
