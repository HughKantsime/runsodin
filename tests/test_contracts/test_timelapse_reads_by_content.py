"""A copied media tree can be read by content; nothing else about admission relaxes."""
import os
import shutil
import stat
import time

import pytest
from sqlalchemy import text

from core.timelapse_recipes import make_recipe
from tests.test_contracts.test_timelapse_device_renumber import (
    activated, edit, encode, encoder, frame_writer, mark, native_engine, owned_postgres,
    owned_runtime, pg_engine, prepared_source, purge_due, pytestmark, review_db, run,
)

READ_AUDITS = "SELECT count(*) FROM audit_logs WHERE action IN ('timelapse.downloaded','timelapse.viewed')"


def copy_tree(root, *, mtime=False):
    """Make the tree look restored: every inode and ctime is new; mtime optionally moves.

    The original tree stays allocated so that none of its inodes can be reused.
    """
    old = root.with_name(root.name + '-original')
    root.rename(old)
    shutil.copytree(old, root)
    for source in [old, *old.rglob('*')]:
        dest = root / source.relative_to(old)
        before = source.stat()
        moved = before.st_mtime_ns + (2_000_000_000 if mtime else 0)
        os.utime(dest, ns=(before.st_atime_ns, moved))
        after = dest.stat()
        # Linux stamps ctime from a coarse clock tick, so a copy made in the same tick as the
        # rename can carry the very same ctime. A real restore never does; wait for the next tick.
        for _ in range(200):
            if after.st_ctime_ns != before.st_ctime_ns:
                break
            time.sleep(0.005)
            os.utime(dest, ns=(before.st_atime_ns, moved))
            after = dest.stat()
        assert before.st_ino != after.st_ino and before.st_ctime_ns != after.st_ctime_ns
        assert after.st_mtime_ns == moved and before.st_mode == after.st_mode
        assert (before.st_uid, before.st_gid) == (after.st_uid, after.st_gid)
        if source.is_file():
            assert dest.read_bytes() == source.read_bytes()


def other_owner(monkeypatch, path):
    """No privileged chown: report another owner for exactly one object."""
    target = path.stat()
    key = (target.st_dev, target.st_ino)

    def owner(value):
        if (value.st_dev, value.st_ino) != key:
            return value
        fields, extra = value.__reduce__()[1]
        fields = list(fields)
        fields[stat.ST_UID] += 1
        return os.stat_result(fields, extra)

    real_stat, real_fstat = os.stat, os.fstat
    monkeypatch.setattr(os, 'stat', lambda *a, **kw: owner(real_stat(*a, **kw)))
    monkeypatch.setattr(os, 'fstat', lambda fd: owner(real_fstat(fd)))
    assert path.stat().st_uid != os.geteuid()


def read(client, tid, token, case):
    path = f'/timelapses/{tid}'
    headers = {'Authorization': 'Bearer ' + token}
    if case == 'head':
        return client.head(path + '/download', headers=headers)
    if case == 'range':
        return client.get(path + '/stream', headers={**headers, 'Range': 'bytes=2-9'})
    return client.get(path + '/' + case, headers=headers)


def assert_read(response, case, original):
    if case == 'head':
        assert response.status_code == 200, response.text
        assert response.content == b'' and int(response.headers['content-length']) == len(original)
    elif case == 'range':
        assert response.status_code == 206 and response.content == original[2:10]
    else:
        assert response.status_code == 200, response.text
        assert response.content == original


READS = ['download', 'head', 'stream', 'video', 'range']


@pytest.fixture(autouse=True)
def fresh_view_windows():
    # The view-audit window cache is keyed by engine, and the PostgreSQL engine is shared by the
    # whole module while each test starts from an empty ledger: forget windows between tests.
    from core import audit_views
    with audit_views._cache_lock:
        audit_views._cache.clear()
    yield


@pytest.mark.parametrize('mtime', [False, True], ids=['mtime-kept', 'mtime-changed'])
@pytest.mark.parametrize('case', READS)
def test_copied_recording_is_read(activated, case, mtime):
    client, engine, root, tid, nonce, token = activated
    original = next(root.glob('encode_*.mp4')).read_bytes()
    copy_tree(root, mtime=mtime)
    assert_read(read(client, tid, token, case), case, original)
    # Nothing stored is rewritten by a read.
    with engine.connect() as db:
        assert db.execute(text('SELECT ownership_operation_id FROM timelapses WHERE id=:id'),
                          {'id': tid}).scalar_one() == nonce


@pytest.mark.parametrize('mtime', [False, True], ids=['mtime-kept', 'mtime-changed'])
@pytest.mark.parametrize('kind', ['speed', 'trim'])
def test_copied_edit_result_is_read(activated, edit, kind, mtime):
    client, engine, root, tid, nonce, token = activated
    recipe = make_recipe('speed', multiplier=2) if kind == 'speed' else make_recipe('trim', start_seconds=0, end_seconds=.09)
    receipt = run(edit, recipe=recipe)
    assert receipt['phase'] == 'complete' and receipt['playback_available']
    result = receipt['result_tid']
    assert (result != tid) == (kind == 'speed')
    with engine.connect() as db:
        filename = db.execute(text('SELECT filename FROM timelapses WHERE id=:id'), {'id': result}).scalar_one()
    original = (root / filename).read_bytes()
    copy_tree(root, mtime=mtime)
    for case in READS:
        assert_read(read(client, result, token, case), case, original)
    if kind == 'speed':
        # The source of the copy is still its own readable recording.
        assert read(client, tid, token, 'download').status_code == 200


REFUSED = {
    'byte_changed': 'object_changed',
    'other_file_same_size': 'object_changed',
    'symlink_at_path': 'object_changed',
    'hard_linked': 'object_changed',
    'group_writable': 'object_changed',
    'file_other_owner': 'object_changed',
    'root_other_owner': 'writer_active',
    'root_group_writable': 'writer_active',
    'root_mode_changed': 'object_changed',
    'parent_symlink': 'writer_active',
    'not_ready': 'writer_active',
    'retirement_set': 'writer_active',
}

# DELETE reasons at 009b27f9, independent of the reader's admission result.
UNCONFIRMED_DELETE = {
    'byte_changed': 'object_changed',
    'other_file_same_size': 'object_changed',
    'symlink_at_path': 'object_changed',
    'hard_linked': 'object_changed',
    'group_writable': 'object_changed',
    'file_other_owner': 'object_changed',
    'root_other_owner': 'phase_uncertain',
    'root_group_writable': 'phase_uncertain',
    'root_mode_changed': 'object_changed',
    'parent_symlink': 'phase_uncertain',
    'not_ready': 'writer_active',
    'retirement_set': 'ownership_changed',
}


@pytest.mark.parametrize('mtime', [False, True], ids=['mtime-kept', 'mtime-changed'])
@pytest.mark.parametrize('case', sorted(REFUSED))
def test_copied_recording_still_refused(activated, monkeypatch, case, mtime):
    client, engine, root, tid, nonce, token = activated
    name = next(root.glob('encode_*.mp4')).name
    copy_tree(root, mtime=mtime)
    video = root / name
    data = video.read_bytes()
    mode = stat.S_IMODE(video.stat().st_mode)
    outside = root.with_name(root.name + '-outside')
    if case == 'byte_changed':
        video.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        assert video.stat().st_size == len(data)
    elif case == 'other_file_same_size':
        other = root / 'other'
        other.write_bytes(bytes(len(data)))
        other.chmod(mode)
        os.replace(other, video)
    elif case == 'symlink_at_path':
        video.rename(outside)
        video.symlink_to(outside)
        assert outside.read_bytes() == data
    elif case == 'hard_linked':
        os.link(video, outside)
        assert video.stat().st_nlink == 2
    elif case == 'group_writable':
        video.chmod(mode | stat.S_IWGRP)
    elif case == 'file_other_owner':
        other_owner(monkeypatch, video)
    elif case == 'root_other_owner':
        other_owner(monkeypatch, root)
    elif case == 'root_group_writable':
        root.chmod(stat.S_IMODE(root.stat().st_mode) | stat.S_IWGRP)
    elif case == 'root_mode_changed':
        changed = stat.S_IMODE(root.stat().st_mode) ^ stat.S_IXOTH
        root.chmod(changed)
    elif case == 'parent_symlink':
        # The storage root is the only directory above a published recording.
        root.rename(outside)
        root.symlink_to(outside, target_is_directory=True)
        assert (root / name).read_bytes() == data
    elif case == 'not_ready':
        with engine.begin() as db:
            assert db.execute(text("UPDATE timelapses SET status='encoding' WHERE id=:id"), {'id': tid}).rowcount == 1
    elif case == 'retirement_set':
        from core.timelapse_request_budget import VerificationBudget
        from modules.archives.timelapse_lifetime_prepare import prepare_request_lifetime_retirement
        from tests.test_contracts.test_timelapse_lifetime_action import credential
        # Sealed on the original tree, as the product does; the copy follows.
        shutil.rmtree(root)
        root.with_name(root.name + '-original').rename(root)
        prepare_request_lifetime_retirement(engine, root, tid, credential(engine), expected_nonce=nonce,
                                            budget=VerificationBudget())
        with engine.connect() as db:
            assert db.execute(text('SELECT retirement_operation_id FROM timelapses WHERE id=:id'),
                              {'id': tid}).scalar_one() is not None
        copy_tree(root, mtime=mtime)
    with engine.connect() as db:
        audits = db.execute(text(READ_AUDITS)).scalar_one()
    for endpoint in READS:
        response = read(client, tid, token, endpoint)
        assert response.status_code == 503, (endpoint, response.status_code, response.text)
        if endpoint == 'head':
            assert response.content == b''
        else:
            assert response.json()['detail'] == 'Timelapse admission refused: ' + REFUSED[case]
    with engine.connect() as db:
        assert db.execute(text(READ_AUDITS)).scalar_one() == audits
    response = client.delete(f'/timelapses/{tid}', headers={
        'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'})
    assert response.status_code == 503
    assert response.json()['detail'] == 'Timelapse retirement refused: ' + UNCONFIRMED_DELETE[case]
    assert video.exists()


def test_copied_recording_refused_without_acknowledgement(activated, edit):
    """Reading a recording never confirms a moved folder for deletion."""
    from modules.archives.timelapse_frame_publication import FramePublicationUnavailable

    client, engine, root, tid, nonce, token = activated
    name = next(root.glob('encode_*.mp4')).name
    copy_tree(root)
    video = root / name
    original = video.read_bytes()
    headers = {'Authorization': 'Bearer ' + token, 'If-Match': f'"{nonce}"'}
    path = f'/timelapses/{tid}'
    assert_read(read(client, tid, token, 'download'), 'download', original)

    for kind, body in [('trim', {'start_seconds': 0, 'end_seconds': .09}), ('speed', {'multiplier': 2})]:
        response = client.post(path + '/' + kind, headers=headers,
                               json={'operation_id': ('a' if kind == 'trim' else 'b') * 32, **body})
        assert response.status_code == 503
        assert response.json()['detail'] == 'Timelapse edit could not be confirmed'
        recipe = make_recipe('speed', multiplier=2) if kind == 'speed' else make_recipe('trim', start_seconds=0, end_seconds=.09)
        # The edit source proof (open_proven_media) still compares stored identity.
        with pytest.raises(FramePublicationUnavailable, match='Frame publication could not be confirmed'):
            run(edit, ('c' if kind == 'trim' else 'd') * 32, recipe=recipe)
    response = client.delete(path, headers=headers)
    assert response.status_code == 503
    assert response.json()['detail'] == 'Timelapse retirement refused: object_changed'
    # Still readable after the refused changes (before controlled marking hides it).
    assert_read(read(client, tid, token, 'download'), 'download', original)
    mark(engine, tid)
    assert purge_due(engine, root) == 0

    assert video.read_bytes() == original
    with engine.connect() as db:
        assert db.execute(text('SELECT status FROM timelapses WHERE id=:id'), {'id': tid}).scalar_one() == 'ready'
        assert db.execute(text("SELECT count(*) FROM timelapse_publications WHERE kind IN ('trim','speed')")).scalar_one() == 0
        assert db.execute(text('SELECT count(*) FROM timelapse_retirements')).scalar_one() == 0


def test_matching_recording_is_unchanged(activated):
    client, engine, root, tid, nonce, token = activated
    video = next(root.glob('encode_*.mp4'))
    original = video.read_bytes()
    before = video.stat()
    for case in READS:
        assert_read(read(client, tid, token, case), case, original)
    after = video.stat()
    assert (before.st_ino, before.st_mtime_ns, before.st_ctime_ns) == (after.st_ino, after.st_mtime_ns, after.st_ctime_ns)
    with engine.connect() as db:
        # HEAD writes no entry; both attachments do; repeated views share one.
        assert db.execute(text("SELECT count(*) FROM audit_logs WHERE action='timelapse.downloaded'")).scalar_one() == 2
        assert db.execute(text("SELECT count(*) FROM audit_logs WHERE action='timelapse.viewed'")).scalar_one() == 1
    # An uncopied recording with changed bytes is refused exactly as before.
    data = video.read_bytes()
    video.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    os.utime(video, ns=(before.st_atime_ns, before.st_mtime_ns))
    response = read(client, tid, token, 'download')
    assert response.status_code == 503 and 'object_changed' in response.text


@pytest.mark.parametrize('copied', [False, True], ids=['in-place', 'copied'])
def test_missing_file_is_not_found_without_audit(activated, copied):
    client, engine, root, tid, nonce, token = activated
    name = next(root.glob('encode_*.mp4')).name
    if copied:
        copy_tree(root)
    (root / name).unlink()
    for case in READS:
        response = read(client, tid, token, case)
        assert response.status_code == 404, (case, response.status_code, response.text)
        if case == 'head':
            assert response.content == b''
        else:
            assert response.json() == {'detail': 'Timelapse not found'}
        assert name not in response.text
    with engine.connect() as db:
        assert db.execute(text(READ_AUDITS)).scalar_one() == 0
        assert db.execute(text('SELECT status FROM timelapses WHERE id=:id'), {'id': tid}).scalar_one() == 'ready'
