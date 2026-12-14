"""Published media survives a mount renumber with every other fact intact."""
import fcntl
import io
import os
import sys
import zipfile
from stat import ST_DEV

import pytest
from sqlalchemy import text

from core import db_compat
from core.timelapse_recipes import make_recipe
from modules.archives.controlled_retention import purge_due
from tests.test_contracts.test_controlled_parts_retention import mark
from tests.test_contracts.test_timelapse_retirement_prepare import owned_plan, prepare
from tests.test_contracts.test_timelapse_quarantine_binding import bind
from tests.test_contracts.test_timelapse_staging import stage
from tests.test_contracts.test_timelapse_drain import drain
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine as owned_postgres
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_project_zip_roundtrip import (
    _export, _import, _seed_file, project_client, storage, token_client,
)
from tests.test_contracts.test_timelapse_edit_publication import edit, run
from tests.test_contracts.test_timelapse_encoder_publication import encode
from tests.test_contracts.test_timelapse_route_activation import (
    activated, prepared_source, encoder, frame_writer, owned_runtime,
)


pytestmark = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True,
)


@pytest.fixture(scope='module')
def pg_engine(request):
    try:
        return request.getfixturevalue('owned_postgres')
    except pytest.skip.Exception:
        pytest.fail('Local PostgreSQL fixture unavailable')


@pytest.fixture
def review_db(native_engine, monkeypatch):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    monkeypatch.setattr(db_compat, 'IS_POSTGRES', native_engine.dialect.name == 'postgresql')
    with review_session(native_engine) as session:
        yield session


def renumber(monkeypatch, root, *, separate=None, saved_times=None):
    """Change stat, fstat and DirEntry.stat for just this tree, including new files."""
    root = str(root.resolve())
    stat, fstat, scandir = os.stat, os.fstat, os.scandir

    def path_for_fd(fd):
        try:
            if sys.platform == 'darwin':
                return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b'\0')[0])
            return os.readlink('/proc/self/fd/' + str(fd))
        except OSError:
            return ''

    def location(path, directory=None):
        if isinstance(path, int):
            return path_for_fd(path)
        if directory is not None:
            return os.path.join(path_for_fd(directory), os.fsdecode(path))
        return os.path.abspath(path)

    def shifted(s, path):
        if path == root or path.startswith(root + '/'):
            fields, extra = s.__reduce__()[1]
            fields = list(fields)
            # A nested filesystem can even receive the root's old number.
            fields[ST_DEV] += 0 if path == separate else 70
            if saved_times and path == saved_times[0]:
                # Isolate inode and digest refusals from incidental timestamp changes.
                original = saved_times[1]
                extra.update(st_mtime_ns=original.st_mtime_ns, st_ctime_ns=original.st_ctime_ns,
                             st_mtime=original.st_mtime, st_ctime=original.st_ctime)
            return os.stat_result(fields, extra)
        return s

    monkeypatch.setattr(os, 'stat', lambda p, **kw: shifted(stat(p, **kw), location(p, kw.get('dir_fd'))))
    monkeypatch.setattr(os, 'fstat', lambda fd: shifted(fstat(fd), path_for_fd(fd)))

    class Entry:
        def __init__(self, entry, parent):
            self.entry = entry
            self.path = os.path.join(parent, entry.name)

        def __getattr__(self, key):
            return getattr(self.entry, key)

        def stat(self, **kw):
            return shifted(self.entry.stat(**kw), self.path)

    class Entries:
        def __init__(self, entries, parent):
            self.entries = entries
            self.parent = parent

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.entries.close()

        def __iter__(self):
            return (Entry(entry, self.parent) for entry in self.entries)

    def scan(path='.'):
        parent = location(path)
        entries = scandir(path)
        return Entries(entries, parent) if parent == root or parent.startswith(root + '/') else entries

    monkeypatch.setattr(os, 'scandir', scan)


@pytest.mark.parametrize('case', ['download', 'head', 'stream', 'video', 'range', 'delete', 'unchanged'])
def test_published_http(activated, monkeypatch, case):
    client, engine, root, tid, nonce, token = activated
    stored = next(root.glob('encode_*.mp4'))
    original = stored.read_bytes()
    if case != 'unchanged':
        renumber(monkeypatch, root)
    path = f'/timelapses/{tid}'
    headers = {'Authorization': 'Bearer ' + token}
    if case == 'delete':
        response = client.delete(path, headers={**headers, 'If-Match': f'"{nonce}"'})
        assert response.status_code == 204
        assert not stored.exists()
    elif case == 'head':
        response = client.head(path + '/download', headers=headers)
        assert response.status_code == 200
        assert response.content == b'' and int(response.headers['content-length']) == len(original)
    elif case == 'range':
        response = client.get(path + '/stream', headers={**headers, 'Range': 'bytes=2-9'})
        assert response.status_code == 206 and response.content == original[2:10]
    else:
        endpoint = 'download' if case == 'unchanged' else case
        response = client.get(path + '/' + endpoint, headers=headers)
        assert response.status_code == 200 and response.content == original


@pytest.mark.parametrize('case', ['same_bytes', 'different_root', 'different_device', 'digest'])
def test_changed_media_refused(activated, monkeypatch, case):
    client, engine, root, tid, nonce, token = activated
    video = next(root.glob('encode_*.mp4'))
    original = video.stat()
    content = video.read_bytes()
    if case == 'same_bytes':
        copy = root / 'copy'
        copy.write_bytes(video.read_bytes())
        copy.chmod(original.st_mode & 0o7777)
        os.replace(copy, video)
    elif case == 'different_root':
        root.rename(root.with_name('original-root'))
        root.mkdir(mode=0o700)
    elif case == 'digest':
        data = video.read_bytes()
        video.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    renumber(monkeypatch, root, separate=str(video) if case == 'different_device' else None,
             saved_times=(str(video), original) if case in ('same_bytes', 'digest') else None)
    headers = {'Authorization': 'Bearer ' + token}
    response = client.get(f'/timelapses/{tid}/download', headers=headers)
    if case == 'same_bytes':
        # B214a: reads are admitted by content; bytes that hash to the stored digest are the recording.
        assert response.status_code == 200 and response.content == content
    elif case == 'different_root':
        # B214a: an empty replacement root has no file to read.
        assert response.status_code == 404
        replacement = root / video.name
        replacement.write_bytes(bytes(byte ^ 1 for byte in content))
        replacement.chmod(original.st_mode & 0o7777)
        response = client.get(f'/timelapses/{tid}/download', headers=headers)
        assert response.status_code == 503 and 'object_changed' in response.text
    else:
        assert response.status_code == 503 and 'object_changed' in response.text
    if case in ('same_bytes', 'different_root'):
        # Removal still requires the stored identity.
        before = video.stat().st_ino, video.read_bytes()
        response = client.delete(f'/timelapses/{tid}', headers={**headers, 'If-Match': f'"{nonce}"'})
        if case == 'same_bytes':
            assert response.status_code == 409
            detail = response.json()['detail']
            assert detail['reason'] == 'object_changed'
            assert [item['relative_path'] for item in detail['leftovers']] == [video.name]
        else:
            # A replaced media root cannot be trusted for release.
            assert response.status_code == 503 and 'object_changed' in response.text
        assert (video.stat().st_ino, video.read_bytes()) == before
        with engine.connect() as db:
            assert db.execute(text('SELECT status FROM timelapses WHERE id=:id'), {'id': tid}).scalar_one() == 'ready'


def test_retention(prepared_source, monkeypatch):
    engine, root, tid, _, nonce = prepared_source
    mark(engine, tid)
    renumber(monkeypatch, root)
    assert purge_due(engine, root) == 1
    assert not list(root.glob('encode_*.mp4'))


@pytest.mark.parametrize('kind', ['trim', 'speed'])
def test_edit(edit, monkeypatch, kind):
    engine, root = edit[1:3]
    device = root.stat().st_dev
    renumber(monkeypatch, root)
    recipe = make_recipe('speed', multiplier=2) if kind == 'speed' else make_recipe('trim', start_seconds=0, end_seconds=.09)
    receipt = run(edit, recipe=recipe)
    assert receipt['phase'] == 'complete' and receipt['playback_available']
    assert run(edit, recipe=recipe) == receipt
    with engine.connect() as db:
        assert set(db.execute(text('SELECT root_device FROM timelapse_media_lifetimes')).scalars()) == {device}
        assert set(db.execute(text('SELECT device FROM timelapse_publication_facts')).scalars()) == {device}


def test_append(frame_writer, monkeypatch):
    writer, tid, root, nonce = frame_writer
    def append():
        return writer.capture_frame(77, tid, nonce=nonce, job_id=444)
    assert append()
    renumber(monkeypatch, root)
    assert append()
    assert len(list(root.glob('frames_*/*.jpg'))) == 2


def test_restart(encoder, review_db, monkeypatch):
    writer, tid, root, nonce, module, orders = encoder
    advance = module.EncodeJournal._advance
    def cut(self, identifier, expected, target, **kw):
        result = advance(self, identifier, expected, target, **kw)
        if target == 'output_ready':
            raise RuntimeError('interrupted after output was journaled')
        return result
    with monkeypatch.context() as patch:
        patch.setattr(module.EncodeJournal, '_advance', cut)
        assert not encode(encoder)
    def phase():
        value = review_db.execute(text("SELECT phase FROM timelapse_publications WHERE kind='encode'")).scalar_one()
        review_db.rollback()
        return value
    assert phase() == 'output_ready'
    renumber(monkeypatch, root)
    writer.finalize_stale_timelapses()
    assert phase() == 'complete'
    assert len(orders) == 1


def test_completed_project_import(project_client, review_db, storage, monkeypatch):
    client, issue = project_client
    source = _seed_file(review_db, storage)
    imported = _import(client, issue, _export(client, issue))
    assert imported.status_code == 200
    project = imported.json()['id']
    renumber(monkeypatch, storage)
    response = client.get(f'/projects/{project}/export', headers=issue(['read:jobs']))
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.read('files/000.3mf') == source.read_bytes()


def test_independent_capture_still_fences_foreign_inode(frame_writer, review_db, monkeypatch):
    from core.timelapse_manifest import _root
    from core.timelapse_media_lock import acquire_media_guard
    from core.timelapse_request_budget import VerificationBudget
    from modules.archives.timelapse_lifetime_action import _sharing
    from modules.archives.timelapse_retirement import RetirementUnavailable
    from modules.archives.timelapse_snapshot_graph import fence_graph_scope

    writer, tid, root, nonce = frame_writer
    assert writer.capture_frame(77, tid, nonce=nonce, job_id=444)
    original = next(root.glob('frames_*/*.jpg')).stat()
    renumber(monkeypatch, root)
    review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,print_file_id,charged_to_org_id,status) "
                           "VALUES(445,'Next print',77,111,1,'printing')"))
    review_db.commit()
    ticket = writer.get_or_create_timelapse(review_db, 77, 445, return_ticket=True)
    assert writer.capture_frame(77, ticket.timelapse_id, nonce=ticket.nonce, job_id=445)
    # A prospective membership claim collides only by physical identity.
    # Neither the name nor the two stored absolute device numbers match.
    with acquire_media_guard(root, ticket.timelapse_id) as guard, _root(root) as (_, live):
        assert original.st_dev != live.device
        scope = fence_graph_scope(review_db, guard, live, retirement_proofs=True)
        plan = dict(binding={'lifetime_nonce': ticket.nonce}, publications=[], namespaces=[],
                    intent={'timelapse_id': ticket.timelapse_id}, objects=[dict(
                        relative_path='candidate', inode=original.st_ino, device=live.device, state='planned')])
        devices = set(review_db.execute(text('SELECT root_device FROM timelapse_media_lifetimes')).scalars())
        assert devices == {original.st_dev, live.device}
        # No matching inode is a valid independent retirement candidate.
        plan['objects'][0]['inode'] = live.inode
        _sharing(review_db, plan, partition=([], []), graph_scope=scope, budget=VerificationBudget())
        plan['objects'][0]['inode'] = original.st_ino
        with pytest.raises(RetirementUnavailable) as refused:
            _sharing(review_db, plan, partition=([], []), graph_scope=scope, budget=VerificationBudget())
        assert refused.value.reason == 'shared_workspace'


def test_resume_legacy_retirement(owned_plan, monkeypatch):
    engine, root, *_ = owned_plan
    stored_device = root.stat().st_dev
    assert prepare(owned_plan).created
    with monkeypatch.context() as first_mount:
        renumber(first_mount, root)
        assert bind(owned_plan).created
        assert stage(owned_plan).state == 'staged'
    # Restore the old mount number to exercise recovery in both directions.
    assert not bind(owned_plan).created
    assert drain(owned_plan).state == 'complete'
    with engine.connect() as db:
        assert db.execute(text('SELECT device FROM timelapse_retirement_quarantine')).scalar_one() == stored_device


def test_encode_old_frames_passes_current_facts_to_worker(encoder, monkeypatch):
    from core.timelapse_media_worker import read_frame

    _, _, root, _, module, orders = encoder
    renumber(monkeypatch, root)
    transport = module.complete_media_transport

    def check(group, manifest, **kwargs):
        for frame in manifest['frames']:
            read_frame(kwargs['namespace_fd'], frame, group._media_capability.facts[0], kwargs['deadline'])
        return transport(group, manifest, **kwargs)

    monkeypatch.setattr(module, 'complete_media_transport', check)
    assert encode(encoder)
    assert orders == [[1, 3, 10]]


def test_drain_after_renumber_of_staged_retirement(owned_plan, monkeypatch):
    engine, root, *_ = owned_plan
    stored_device = root.stat().st_dev
    assert prepare(owned_plan).created
    assert bind(owned_plan).created
    assert stage(owned_plan).state == 'staged'
    with monkeypatch.context() as second_mount:
        renumber(second_mount, root)
        assert drain(owned_plan).state == 'complete'
    with engine.connect() as db:
        assert db.execute(text('SELECT device FROM timelapse_retirement_quarantine')).scalar_one() == stored_device


def test_prepare_bind_stage_drain_each_on_a_new_number(owned_plan, monkeypatch):
    engine, root, *_ = owned_plan
    with monkeypatch.context() as m:
        renumber(m, root)
        assert prepare(owned_plan).created
        assert bind(owned_plan).created
    assert stage(owned_plan).state == 'staged'
    with monkeypatch.context() as m:
        renumber(m, root)
        assert drain(owned_plan).state == 'complete'
